# Catalog

Every extension installs the same way: download its `.lxpkg` from
[Releases](../../releases) and import it with **File → Extensions →
Import extension...** (or drag & drop the file onto the dialog). Language
packs are enabled afterwards in **Tools → Preferences → General**; extra
nodes appear in the node library under their own category.

- Target core release: **LynceusScan `0.1.0b7`** (Beta 7)
- Live signed catalog: https://extensiones-lynceus.lynceusscan.workers.dev/v1/index.json (`key_id: lynceus-2026-01`, 20 packages: 6 node packs at `0.1.4`, 14 locale packs at `0.1.1`)

| File | Kind | Id | Name | Version | Category | License | Notes |
|---|---|---|---|---|---|---|---|
| `area_based.lxpkg` | Node | `forestry.area_based` | Area-Based Approach | `0.1.4` | Geospatial / Forestry | GPL-3.0-or-later | Experimental (AI-assisted): EULA shown once before first use |
| `canopy_gaps.lxpkg` | Node | `forestry.canopy_gaps` | Canopy Gaps | `0.1.4` | Geospatial / Forestry | GPL-3.0-or-later | Experimental (AI-assisted): EULA shown once before first use |
| `height_strata.lxpkg` | Node | `forestry.height_strata` | Height Strata | `0.1.4` | Geospatial / Forestry | GPL-3.0-or-later | Experimental (AI-assisted): EULA shown once before first use |
| `treetops.lxpkg` | Node | `forestry.treetops` | Treetops | `0.1.4` | Geospatial / Forestry | GPL-3.0-or-later | Experimental (AI-assisted): EULA shown once before first use |
| `crown_delineation.lxpkg` | Node | `forestry.crown_delineation` | Tree Crowns | `0.1.4` | Geospatial / Forestry | GPL-3.0-or-later | Experimental (AI-assisted): EULA shown once before first use |
| `openmeteo.lxpkg` | Node | `openmeteo.query` | Open-Meteo Query | `0.1.4` | Geospatial / Weather | GPL-3.0-or-later | Requires network access to the Open-Meteo API |
| `es.lxpkg` | Locale pack | `es` | Español | `0.1.1` | — | GPL-3.0-or-later | Enables Spanish in Preferences (4,638 keys) |
| `ru.lxpkg` | Locale pack | `ru` | Русский | `0.1.1` | — | GPL-3.0-or-later | Enables Russian in Preferences (4,638 keys) |
| `it.lxpkg` | Locale pack | `it` | Italiano | `0.1.1` | — | GPL-3.0-or-later | Enables Italian in Preferences (4,638 keys) |
| `pt-BR.lxpkg` | Locale pack | `pt-BR` | Português (Brasil) | `0.1.1` | — | GPL-3.0-or-later | Enables Brazilian Portuguese in Preferences (4,638 keys) |
| `zh.lxpkg` | Locale pack | `zh` | 中文简体 | `0.1.1` | — | GPL-3.0-or-later | Enables Simplified Chinese in Preferences (4,638 keys) |
| `hi.lxpkg` | Locale pack | `hi` | हिन्दी | `0.1.1` | — | GPL-3.0-or-later | Enables Hindi in Preferences (4,638 keys) |
| `ar.lxpkg` | Locale pack | `ar` | العربية | `0.1.1` | — | GPL-3.0-or-later | Enables Arabic in Preferences (right-to-left layout, 4,638 keys) |
| `fr.lxpkg` | Locale pack | `fr` | Français | `0.1.1` | — | GPL-3.0-or-later | Enables French in Preferences (4,638 keys) |
| `bn.lxpkg` | Locale pack | `bn` | বাংলা | `0.1.1` | — | GPL-3.0-or-later | Enables Bengali in Preferences (4,638 keys) |
| `de.lxpkg` | Locale pack | `de` | Deutsch | `0.1.1` | — | GPL-3.0-or-later | Enables German in Preferences (4,638 keys) |
| `id.lxpkg` | Locale pack | `id` | Bahasa Indonesia | `0.1.1` | — | GPL-3.0-or-later | Enables Indonesian in Preferences (4,638 keys) |
| `ja.lxpkg` | Locale pack | `ja` | 日本語 | `0.1.1` | — | GPL-3.0-or-later | Enables Japanese in Preferences (4,638 keys) |
| `ko.lxpkg` | Locale pack | `ko` | 한국어 | `0.1.1` | — | GPL-3.0-or-later | Enables Korean in Preferences (4,638 keys) |
| `pl.lxpkg` | Locale pack | `pl` | Polski | `0.1.1` | — | GPL-3.0-or-later | Enables Polish in Preferences (4,638 keys) |

Notes:

- The forestry nodes ship an **EULA** (experimental, AI-assisted: verify
  every output with a qualified professional) and stamp the matching
  disclaimer into each product.
- Language packs (`0.1.1`) are complete catalogs for the LynceusScan `0.1.0b7`
  core string set (4,638 keys each, 100% parity); importing one only enables
  the language, it never activates it alone.
- `locales/_core_strings.json` (not distributed) is the core string snapshot
  consumed by the test suite, not by the application.
- The app version each pack targets is listed in its `manifest.json`
  (`compatibility`, when present).
