"""Logins for sources that need an account (NASA Earthdata, ...), so that their files download like any other.

Two kinds, either or both: a user name and password, or a token the account hands out (Earthdata: "Generate Token" in the profile; it runs
out after a few months). A token is used while it is valid, the password otherwise.

Both are kept in the system's own keychain (Windows Credential Manager, macOS Keychain, the Secret Service on Linux) through `keyring`, never in a
project, in SOURCES.md or in the app's settings. Without a stored password, a ~/.netrc (Windows: ~/_netrc too) entry for the account's sign-in
host is used, the way NASA's own instructions set one up.

Where they go, over https only, decided again at every hop of a redirect (a header is never carried on to the next host):
- the password only to the account's own sign-in host: a data server sends the download there (Earthdata Login's OAuth redirect), the sign-in
  host sends it back with a code, and the data server hands out a cookie for the rest of the run;
- the token to the account's own hosts (`token_hosts`: Earthdata and the data centres that use it), never to anyone else, such as the storage a
  data centre sends the bytes from.
A SOURCES.md entry belongs to an account if its `login:` names it (`- login: NASA Earthdata`)."""
import base64
import datetime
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

SERVICE = "DEM-Tiler"                       # the keychain entries' service name; user names: the account's key, and key + TOKEN
TOKEN = ".token"
STAND_IN = "DEM_TILER_LOGIN_HOST"           # tests: an address on this computer that stands in for every sign-in host (http allowed only then);
                                            # any host on this computer then also counts as one of the account's own, for tokens
REMEMBER_S = 2.0                            # stored() is asked for every file shown: the keychain is read at most this often
CHECK_TIMEOUT_S = 30
SOON_DAYS = 14                              # a token running out within this many days is pointed out


@dataclass(frozen=True)
class Account:
    key: str                                # in the keychain
    name: str                               # on screen
    host: str                               # where the user name and password may go
    signup: str                             # where to make an account
    check: str                              # path on the host that answers 200 to a good login, 401 to a bad one
    words: tuple                            # a `login:` in SOURCES.md that contains one of these (any case) is this account
    token_hosts: tuple = ()                 # hosts a token may go to: a name, or ".name" for it and everything below it
    token_page: str = ""                    # where to make a token
    note: str = ""                          # shown with it in the app
    short: str = ""                         # the login's short name on screen ("EDL credentials"); empty = name


ACCOUNTS = {a.key: a for a in (
    Account("earthdata", "NASA Earthdata", "urs.earthdata.nasa.gov", "https://urs.earthdata.nasa.gov/users/new", "/api/users/tokens",
            ("earthdata",), (".earthdata.nasa.gov", ".earthdatacloud.nasa.gov", ".nsidc.org"), "https://urs.earthdata.nasa.gov/profile",
            "Free. Used for NSIDC data: GIMP, BedMachine, glacier inventories. Either a token (Profile, Generate Token; it runs out after a few "
            "months) or your user name and password. Some data centres ask once, in a browser, to be allowed to use your account.", "EDL"),
)}


class NoKeychain(Exception):
    """This system has no keychain that keyring can use; the text says what to do instead."""


class NotAToken(ValueError):
    pass


def of(login):
    """The account a `login:` text of SOURCES.md means; None if it is none of ours."""
    text = (login or "").lower()
    return next((a for a in ACCOUNTS.values() if any(w in text for w in a.words)), None)


def base(account):
    """https://host, or the stand-in's address."""
    return (os.environ.get(STAND_IN) or f"https://{account.host}").rstrip("/")


def _is_sign_in(account, url):
    here, there = urllib.parse.urlsplit(base(account)), urllib.parse.urlsplit(url)
    return (there.scheme, there.netloc.lower()) == (here.scheme, here.netloc.lower()) and (here.scheme == "https" or bool(os.environ.get(STAND_IN)))


def goes_to_sign_in(account, url):
    """Did a download end up at the sign-in page instead of the file?"""
    return _is_sign_in(account, url)


def token_may_go(account, url):
    """May the account's token be sent with a request to this address?"""
    there = urllib.parse.urlsplit(url)
    host = (there.hostname or "").lower()
    if os.environ.get(STAND_IN) and host in ("127.0.0.1", "localhost"):
        return True
    return there.scheme == "https" and any(host == h.lstrip(".") or (h.startswith(".") and host.endswith(h)) for h in account.token_hosts)


# ---------------------------------------------------------------- tokens
def token_facts(token):
    """{'user': ..., 'expires': datetime (UTC) or None} from the token itself (a JWT: its middle part is JSON). NotAToken if it isn't one."""
    parts = token.strip().split(".")
    if len(parts) != 3 or not all(parts):
        raise NotAToken("this is not a token: it should be one long line of three parts with dots between them")
    try:
        body = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    except (ValueError, TypeError):
        raise NotAToken("this is not a token: its middle part can't be read")
    if not isinstance(body, dict):
        raise NotAToken("this is not a token: its middle part can't be read")
    exp = body.get("exp")
    expires = datetime.datetime.fromtimestamp(exp, datetime.timezone.utc) if isinstance(exp, (int, float)) else None
    return {"user": body.get("uid") or body.get("sub") or "", "expires": expires}


def _now():
    return datetime.datetime.now(datetime.timezone.utc)


def token_state(token):
    """'valid', 'soon' (within SOON_DAYS) or 'expired'."""
    expires = token_facts(token)["expires"]
    if expires is None:
        return "valid"
    left = expires - _now()
    return "expired" if left.total_seconds() <= 0 else "soon" if left.days < SOON_DAYS else "valid"


# ---------------------------------------------------------------- the keychain
def _keyring():
    try:
        import keyring
        return keyring
    except ImportError:
        return None


KEYCHAINS = {                               # keyring's backends (module.Class) -> what the system calls them
    "keyring.backends.Windows.WinVaultKeyring": "Windows Credential Manager",
    "keyring.backends.macOS.Keyring": "the macOS Keychain",
    "keyring.backends.SecretService.Keyring": "the system's Secret Service (GNOME Keyring or KWallet)",
    "keyring.backends.kwallet.DBusKeyring": "KWallet",
    "keyring.backends.libsecret.Keyring": "the system's Secret Service (GNOME Keyring or KWallet)",
}


def keychain_name():
    """What the system's encrypted store for passwords is called, as keyring uses it; None if there is none it can use."""
    keyring = _keyring()
    if keyring is None:
        return None
    try:
        found = keyring.get_keyring()
    except Exception:
        return None
    backends = [found] + list(getattr(found, "backends", []))          # a chainer holds the real ones
    for b in backends:
        name = KEYCHAINS.get(f"{type(b).__module__}.{type(b).__name__}")
        if name:
            return name
    if any(type(b).__module__.startswith(("keyring.backends.fail", "keyring.backends.null")) for b in backends):
        return None
    return f"the system's keychain ({type(found).__name__})"


_remembered = {}


def forget_remembered():
    _remembered.clear()


def _remember(key, read):
    now = time.monotonic()
    if key in _remembered and now - _remembered[key][0] < REMEMBER_S:
        return _remembered[key][1]
    found = read()
    _remembered[key] = now, found
    return found


def stored(account):
    """(user, password), or None. From the keychain, else from .netrc."""
    return _remember(account.key, lambda: _from_keychain(account) or _from_netrc(account))


def token(account):
    """The stored token, valid or not; None if there is none."""
    def read():
        found = _keychain_get(account.key + TOKEN)
        try:
            return found if found and token_facts(found) else None
        except NotAToken:
            return None
    return _remember(account.key + TOKEN, read)


def valid_token(account):
    found = token(account)
    return found if found and token_state(found) != "expired" else None


USE_ENV = "DEM_TILER_USE_"                  # + the account's key in capitals: "token" or "login", set by the app's switch


def use(account):
    """'token' or 'login' if only that one may be used (the app's switch); None: either, the token first (command line)."""
    found = os.environ.get(USE_ENV + account.key.upper(), "")
    return found if found in ("token", "login") else None


def used_token(account):
    """The valid token, if tokens may be used."""
    return valid_token(account) if use(account) != "login" else None


def used_login(account):
    """(user, password), if logins may be used."""
    return stored(account) if use(account) != "token" else None


def usable(account):
    """Can files of this account be downloaded now?"""
    return bool(used_token(account) or used_login(account))


def where(account):
    """'keychain', 'netrc' or None: where the user name and password come from."""
    return "keychain" if _from_keychain(account) else "netrc" if _from_netrc(account) else None


def _keychain_get(name):
    keyring = _keyring()
    if keyring is None:
        return None
    try:
        return keyring.get_password(SERVICE, name)
    except Exception:                       # no usable keychain on this system (keyring's own errors, D-Bus, ...)
        return None


def _from_keychain(account):
    text = _keychain_get(account.key)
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


def _keychain_set(account, name, text):
    keyring = _keyring()
    if keyring is None:
        raise NoKeychain("the keyring package is not installed (pip install -r requirements.txt)")
    try:
        keyring.set_password(SERVICE, name, text)
    except Exception as e:
        raise NoKeychain(f"this system's keychain can't be used ({e})"
                         + (f". A ~/.netrc entry for {account.host} works instead of a stored password" if name == account.key else ""))
    forget_remembered()


def _keychain_remove(name):
    keyring = _keyring()
    if keyring is not None:
        try:
            keyring.delete_password(SERVICE, name)
        except Exception:                   # wasn't there
            pass
    forget_remembered()


def store(account, user, password):
    _keychain_set(account, account.key, json.dumps({"user": user, "password": password}))


def remove(account):
    """The password, from the keychain only: a .netrc is the user's own file."""
    _keychain_remove(account.key)


def store_token(account, text):
    """NotAToken if it isn't one, or has run out already."""
    text = text.strip()
    if token_state(text) == "expired":
        raise NotAToken("this token has run out already: make a new one")
    _keychain_set(account, account.key + TOKEN, text)


def remove_token(account):
    _keychain_remove(account.key + TOKEN)


# ---------------------------------------------------------------- using them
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


class _Credentials(urllib.request.BaseHandler):
    """Before every request, the first and each redirect: the password if it is the sign-in host, else the token where it may go, else nothing.
    Put on as an unredirected header, so it never travels on by itself."""
    handler_order = 900                     # after the cookies are put on

    def __init__(self, account, login, token):
        super().__init__()
        self.account, self.login, self.token = account, login, token

    def http_request(self, req):
        if self.login and _is_sign_in(self.account, req.full_url):         # before the token: the sign-in page takes only a password
            req.add_unredirected_header("Authorization", _basic(*self.login))
        elif self.token and token_may_go(self.account, req.full_url):
            req.add_unredirected_header("Authorization", f"Bearer {self.token}")
        return req

    https_request = http_request


def opener(account, context=None):
    """An opener that uses the account's token or login where a server asks for one, with cookies kept for the whole run; None without either.
    .uses: 'token' or 'login'."""
    found_token, login = used_token(account), used_login(account)
    if not found_token and not login:
        return None
    out = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()), urllib.request.HTTPSHandler(context=context),
                                      _Credentials(account, login, found_token))
    out.uses = "token" if found_token else "login"
    return out
