# Catalog

Every extension installs the same way: download its `.lxpkg` from
[Releases](../../releases) and import it with **File → Extensions →
Import extension...** (or drag & drop the file onto the dialog). Language
packs are enabled afterwards in **Tools → Preferences → General**; extra
nodes appear in the node library under their own category.

| File | Kind | Id | Name | Category | License | Notes |
|---|---|---|---|---|---|---|
| `area_based.lxpkg` | Node | `forestry.area_based` | Area-Based Approach | Geospatial / Forestry | GPL-3.0-or-later | Experimental (AI-assisted): EULA shown once before first use |
| `canopy_gaps.lxpkg` | Node | `forestry.canopy_gaps` | Canopy Gaps | Geospatial / Forestry | GPL-3.0-or-later | Experimental (AI-assisted): EULA shown once before first use |
| `height_strata.lxpkg` | Node | `forestry.height_strata` | Height Strata | Geospatial / Forestry | GPL-3.0-or-later | Experimental (AI-assisted): EULA shown once before first use |
| `treetops.lxpkg` | Node | `forestry.treetops` | Treetops | Geospatial / Forestry | GPL-3.0-or-later | Experimental (AI-assisted): EULA shown once before first use |
| `crown_delineation.lxpkg` | Node | `forestry.crown_delineation` | Tree Crowns | Geospatial / Forestry | GPL-3.0-or-later | Experimental (AI-assisted): EULA shown once before first use |
| `openmeteo.lxpkg` | Node | `openmeteo.query` | Open-Meteo Query | Geospatial / Weather | GPL-3.0-or-later | Requires network access to the Open-Meteo API |
| `es.lxpkg` | Locale pack | `es` | Español | — | GPL-3.0-or-later | Enables Spanish in Preferences |
| `ru.lxpkg` | Locale pack | `ru` | Русский | — | GPL-3.0-or-later | Enables Russian in Preferences |
| `it.lxpkg` | Locale pack | `it` | Italiano | — | GPL-3.0-or-later | Enables Italian in Preferences |
| `pt-BR.lxpkg` | Locale pack | `pt-BR` | Português (Brasil) | — | GPL-3.0-or-later | Enables Brazilian Portuguese in Preferences |
| `zh.lxpkg` | Locale pack | `zh` | 中文简体 | — | GPL-3.0-or-later | Enables Simplified Chinese in Preferences |
| `hi.lxpkg` | Locale pack | `hi` | हिन्दी | — | GPL-3.0-or-later | Enables Hindi in Preferences |
| `ar.lxpkg` | Locale pack | `ar` | العربية | — | GPL-3.0-or-later | Enables Arabic in Preferences (right-to-left layout) |
| `fr.lxpkg` | Locale pack | `fr` | Français | — | GPL-3.0-or-later | Enables French in Preferences |
| `bn.lxpkg` | Locale pack | `bn` | বাংলা | — | GPL-3.0-or-later | Enables Bengali in Preferences |
| `de.lxpkg` | Locale pack | `de` | Deutsch | — | GPL-3.0-or-later | Enables German in Preferences |
| `id.lxpkg` | Locale pack | `id` | Bahasa Indonesia | — | GPL-3.0-or-later | Enables Indonesian in Preferences |
| `ja.lxpkg` | Locale pack | `ja` | 日本語 | — | GPL-3.0-or-later | Enables Japanese in Preferences |
| `ko.lxpkg` | Locale pack | `ko` | 한국어 | — | GPL-3.0-or-later | Enables Korean in Preferences |
| `pl.lxpkg` | Locale pack | `pl` | Polski | — | GPL-3.0-or-later | Enables Polish in Preferences |

Notes:

- The forestry nodes ship an **EULA** (experimental, AI-assisted: verify
  every output with a qualified professional) and stamp the matching
  disclaimer into each product.
- Language packs are complete catalogs for the LynceusScan core string set;
  importing one only enables the language, it never activates it alone.
- `locales/_core_strings.json` (not distributed) is the core string snapshot
  consumed by the test suite, not by the application.
- The app version each pack targets is listed in its `manifest.json`
  (`compatibility`, when present).
