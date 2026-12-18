"""Logins for sources that need an account (NASA Earthdata, ...), so that their files download like any other.

Kept in the system's own keychain (Windows Credential Manager, macOS Keychain, the Secret Service on Linux) through `keyring`, never in a project,
in SOURCES.md or in the app's settings. Without a stored one, a ~/.netrc (Windows: ~/_netrc too) entry for the account's sign-in host is used,
the way NASA's own instructions set one up.

A password goes only to its account's own sign-in host, over https: a data server sends the download there (Earthdata Login's OAuth redirect),
the sign-in host sends it back with a code, and the data server hands out a cookie for the rest of the run.
A SOURCES.md entry belongs to an account if its `login:` names it (`- login: NASA Earthdata`)."""
import base64
import json
import netrc
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from http.cookiejar import CookieJar
from pathlib import Path

SERVICE = "DEM-Tiler"                       # the keychain entry's service name; its user name is the account's key
STAND_IN = "DEM_TILER_LOGIN_HOST"           # tests: an address on this computer that stands in for every sign-in host (http allowed only then)
REMEMBER_S = 2.0                            # stored() is asked for every file shown: the keychain is read at most this often
CHECK_TIMEOUT_S = 30


@dataclass(frozen=True)
class Account:
    key: str                                # in the keychain
    name: str                               # on screen
    host: str                               # where the user name and password may go
    signup: str                             # where to make one
    check: str                              # path on the host that answers 200 to a good login, 401 to a bad one
    words: tuple                            # a `login:` in SOURCES.md that contains one of these (any case) is this account
    note: str = ""                          # shown with it in the app


ACCOUNTS = {a.key: a for a in (
    Account("earthdata", "NASA Earthdata", "urs.earthdata.nasa.gov", "https://urs.earthdata.nasa.gov/users/new", "/api/users/tokens",
            ("earthdata",), "Free. Used for NSIDC data: GIMP, BedMachine, glacier inventories. "
                            "Some data centres ask once, in a browser, to be allowed to use your login."),
)}


class NoKeychain(Exception):
    """This system has no keychain that keyring can use; the text says what to do instead."""


def of(login):
    """The account a `login:` text of SOURCES.md means; None if it is none of ours."""
    text = (login or "").lower()
    return next((a for a in ACCOUNTS.values() if any(w in text for w in a.words)), None)


def base(account):
    """https://host, or the stand-in's address."""
    return (os.environ.get(STAND_IN) or f"https://{account.host}").rstrip("/")


def _is_sign_in(account, url):
    here, there = urllib.parse.urlsplit(base(account)), urllib.parse.urlsplit(url)
    return (there.scheme, there.netloc.lower()) == (here.scheme, here.netloc.lower()) and (here.scheme == "https" or os.environ.get(STAND_IN))


def goes_to_sign_in(account, url):
    """Did a download end up at the sign-in page instead of the file?"""
    return bool(_is_sign_in(account, url))


# ---------------------------------------------------------------- the keychain
def _keyring():
    try:
        import keyring
        return keyring
    except ImportError:
        return None


_remembered = {}


def forget_remembered():
    _remembered.clear()


def stored(account):
    """(user, password), or None. From the keychain, else from .netrc."""
    now = time.monotonic()
    if account.key in _remembered and now - _remembered[account.key][0] < REMEMBER_S:
        return _remembered[account.key][1]
    found = _from_keychain(account) or _from_netrc(account)
    _remembered[account.key] = now, found
    return found


def where(account):
    """'keychain', 'netrc' or None."""
    return "keychain" if _from_keychain(account) else "netrc" if _from_netrc(account) else None


def _from_keychain(account):
    keyring = _keyring()
    if keyring is None:
        return None
    try:
        text = keyring.get_password(SERVICE, account.key)
    except Exception:                       # no usable keychain on this system (keyring's own errors, D-Bus, ...)
        return None
    try:
        found = json.loads(text) if text else None
        return (found["user"], found["password"]) if found and found.get("user") and found.get("password") else None
    except (ValueError, TypeError, KeyError):
        return None


def _netrc_files():
    home = Path.home()
    names = [os.environ["NETRC"]] if os.environ.get("NETRC") else [home / ".netrc", home / "_netrc"]
    return [Path(n) for n in names]


def _from_netrc(account):
    host = urllib.parse.urlsplit(base(account)).hostname
    for path in _netrc_files():
        try:
            entry = netrc.netrc(path).authenticators(host)
        except (OSError, netrc.NetrcParseError):
            continue
        if entry and entry[0] and entry[2]:
            return entry[0], entry[2]
    return None


def store(account, user, password):
    keyring = _keyring()
    if keyring is None:
        raise NoKeychain("the keyring package is not installed (pip install -r requirements.txt)")
    try:
        keyring.set_password(SERVICE, account.key, json.dumps({"user": user, "password": password}))
    except Exception as e:
        raise NoKeychain(f"this system's keychain can't be used ({e}). A ~/.netrc entry for {account.host} works instead")
    forget_remembered()


def remove(account):
    """From the keychain only: a .netrc is the user's own file."""
    keyring = _keyring()
    if keyring is not None:
        try:
            keyring.delete_password(SERVICE, account.key)
        except Exception:                   # wasn't there
            pass
    forget_remembered()


# ---------------------------------------------------------------- using it
def _basic(user, password):
    return "Basic " + base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")


def check(account, user, password, context=None):
    """(True, text) if the account takes this login, (False, text) if it turns it down, (None, text) if that can't be told now."""
    request = urllib.request.Request(base(account) + account.check, headers={"Authorization": _basic(user, password), "User-Agent": "file-download/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=CHECK_TIMEOUT_S, context=context) as answer:
            answer.read()
        return True, f"{account.name} takes this login"
    except urllib.error.HTTPError as e:
        e.close()
        if e.code in (401, 403):
            return False, f"{account.name} turns this login down: wrong user name or password"
        return None, f"it could not be checked: {account.name} says error {e.code}, {e.reason}"
    except OSError as e:
        return None, f"it could not be checked: {getattr(e, 'reason', None) or e}"


class _SignIn(urllib.request.HTTPRedirectHandler):
    """Puts the login on a request only when a redirect leads to the account's sign-in host. Never on the first request, never elsewhere:
    the header is not carried on to the next redirect (add_unredirected_header)."""

    def __init__(self, account, user, password):
        super().__init__()
        self.account, self.header = account, _basic(user, password)

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and _is_sign_in(self.account, new.full_url):
            new.add_unredirected_header("Authorization", self.header)
        return new


def opener(account, context=None):
    """An opener that signs in to this account when a server asks for it, with cookies kept for the whole run; None without a stored login."""
    login = stored(account)
    if login is None:
        return None
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()), urllib.request.HTTPSHandler(context=context),
                                       _SignIn(account, *login))
