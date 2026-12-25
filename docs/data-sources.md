---
title: Data sources
---

The data nodes choose, download and combine public data for your map. You can also pick a provider yourself, or use files of your own.

Downloads go to the shared `Sources` folder. The **Sources** tab shows what is there and which projects use it, and lets you check or remove it.

:::{important} Credit the data
Most of this data is free, but some of it must be credited, and some can't be used commercially. **Citations & Info** lists the sources of *your* map with the citations on file.
The tables below are a summary; the providers' own terms apply.
:::

## Elevation

| Source | Cells | Area | Model | Licence |
|---|---|---|---|---|
| Copernicus DEM GLO-90, GLO-30 | 90 m, 30 m | World | Surface | Free, with credit (Copernicus) |
| USGS 3DEP | 30 m, 10 m | United States | Bare ground | Public domain |
| USGS 3DEP IfSAR | 5 m | Alaska | Bare ground | Public domain |
| USGS 3DEP lidar | 1 m | Most of the United States | Bare ground | Public domain |
| NRCan MRDEM | 30 m | Canada | Bare ground | Open Government Licence, Canada |

:::{dropdown} Going deeper: how a source is chosen, and seams between sources
The app takes the coarsest source of the wanted type whose cells are fine enough (see [](concepts/scale.md)). It checks where the tiles really have data, and fills the rest from the next
source. Copernicus comes last, because it covers all land.

Sources use different vertical datums (NAVD88, CGVD2013, EGM2008). Each later source is shifted by the median difference to the one before, where both have data, and then blended in over a few cells.
:::

## Land cover

| Provider | Cells | Area | Years | Licence |
|---|---|---|---|---|
| Annual NLCD (`nlcd`) | 30 m | Lower 48 states | 1985-2025 | Public domain |
| Annual NLCD Hawaii (`nlcd_hawaii`) | 30 m | Hawaii | 2000-2025 | Public domain |
| NLCD Alaska (`nlcd_alaska`) | 30 m | Alaska | 2001, 2011, 2016 | Public domain |
| Land Cover of Canada (`nrcan`) | 30 m | Canada | 2010, 2015, 2020 | Open Government Licence, Canada |
| ESA WorldCover (`worldcover`) | 10 m | World | 2020, 2021 | CC BY 4.0 |
| Esri 10 m land cover (`esri`) | 10 m | World | 2017-2023 | CC BY 4.0 |

*Automatic* takes the national source if it covers the whole map, otherwise WorldCover. Esri is used only if you pick it.

:::{dropdown} Finer regional sources for detailed maps
For maps with a mesh cell under 60 m, *automatic* tries these first, if one of them covers the whole map:

| Provider | Cells | Area |
|---|---|---|
| `iowa_hrlc` | 1 m | Iowa, 2009 |
| `chesapeake` | 1 m | Chesapeake Bay watershed |
| `epa_region3` | 1 m | The rest of Pennsylvania, Virginia and West Virginia |
| `ccap_refined` | 1 m | Maine, Rhode Island and some coasts |
| `ccap_2016` | 1 m | Massachusetts, Connecticut |
| `ccap_hawaii` | 2.4 m | Hawaii |
| `texas_10m` | 10 m | Texas |

Which of their classes count as forest or vegetation is a first choice. Compare the result with an aerial photo.
:::

## Water

| Source | Area | Licence |
|---|---|---|
| USGS National Hydrography Dataset (`nhd`) | US states | Public domain |
| OpenStreetMap, extracts by Geofabrik (`osm`) | World | ODbL: credit © OpenStreetMap contributors |
| HydroRIVERS (river lines) | Used by the US state templates | Free, with credit ([HydroSHEDS](https://www.hydrosheds.org)) |

## Glaciers

| Source | Area | Login |
|---|---|---|
| Randolph Glacier Inventory 6.0 (`rgi6`) | World, without the ice sheets | None |
| Randolph Glacier Inventory 7.0 (`rgi7`) | The same, newer | Earthdata |
| NSIDC Alaska glacier outlines (`alaska`) | Alaska, 1986-2020 | None |
| Glacier outlines of the American West (`west_24k`) | Eight western states | Download by hand |
| GIMP ice mask (`gimp`) | Greenland, ice sheet included | Earthdata |

## Outlines

| Source | Used for | Licence |
|---|---|---|
| US Census Bureau | US states | Public domain |
| Eurostat GISCO | Countries | © EuroGeographics. Free for **non-commercial** use, with credit |
| GADM 4.1 | States and provinces outside the US | Free for **non-commercial** use, no redistribution (Austria: CC BY-SA) |
| Natural Earth | Neighbouring countries | Public domain |
| Norwegian Polar Institute S100 | Svalbard: land, ice, water | CC BY 4.0 |

(earthdata-login)=
## Data that needs a login

A few sources need a free NASA Earthdata account. Store your login or a token in **App settings > Logins**. It is kept in your system's keychain, not in your projects.
Without a login, those files turn into downloads by hand.

(manual-downloads)=
## Files to download by hand

Some sites don't let programs download. The node then says *Waiting: file needed*, and its panel shows the steps:

1. Press **Open page** and download the file in your browser.
2. That's usually all. While a file is needed, the app watches your Downloads folder and copies the file in by itself.
3. If it isn't noticed, drop the file on the panel, or use **Pick file...**.

## Your own data

- **Heights, land cover, water:** *Own files* in the data node. The search is then switched off.
- **Glaciers:** *Source* in the Glaciers node, with no Glacier Data connected.
- **Masks, grids, holes and more:** a [File](#file-node) node.

Files can be inside a `.zip`. They may be in any coordinate system, as long as the file says which.
