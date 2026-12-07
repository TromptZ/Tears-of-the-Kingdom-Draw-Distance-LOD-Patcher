# TotK Draw Distance & LOD Patcher

**More scenery on the horizon, a wider LOD band, the same game.**

Version 1.0.0

![Cover](docs/cover.png)

![UI Preview](docs/ui_preview.png)

TotK Draw Distance & LOD Patcher raises the distance at which Tears of the Kingdom
keeps static scenery alive: trees, rocks, ruins, bridges, cave props and the
terrain pieces that fill the map. It also widens the middle LOD band, so props
stay in their detailed model a little longer before switching.

Everything is done by editing the numbers the game already uses. No shader, mesh
or texture is replaced, and the game keeps its own streaming, culling and
physics rules.

The tool is a portable app: no installer, no Python to install. Point it at
your game folder, pick a preset, click once, then enable the generated mod
in game.

---

## Contents

- [What changes](#what-changes)
- [The three presets](#the-three-presets)
- [What is left alone](#what-is-left-alone)
- [Performance](#performance)
- [Requirements](#requirements)
- [Installation](#installation)
- [Usage](#usage)
- [What the tool writes](#what-the-tool-writes)
- [Uninstalling](#uninstalling)
- [Command line](#command-line)
- [Building from source](#building-from-source)
- [Troubleshooting](#troubleshooting)
- [License](#license)
- [More Tools for TotK PC Recomp](#more-tools-for-totk-pc-recomp)

---

## What changes

Two kinds of data are patched, both in place, byte for byte:

| File | Field | Effect |
| --- | --- | --- |
| `RSDB/ActorInfo.Product.<version>.rstbl.byml.zs` | `DisplayRadius` | How far the actor stays drawn |
| `RSDB/ActorInfo.Product.<version>.rstbl.byml.zs` | `LoadRadius` | How far the actor stays loaded |
| `Pack/ResidentCommon.pack.zs` | `AreaMiddle0DistanceScale` | Length of the middle LOD band |

Only **static scenery** is touched. Rows whose category is `MapStatic`,
`MapMerged`, `MapActive`, `MapActiveNearOnly`, `ObjectGeneral`,
`ObjectGeneralActive`, `ObjectStatic`, `ObjectImmortal` or `Cave` are scaled.
Enemies, NPCs, animals, weapons, armour, shootables, event actors and system
rows keep their original distances: their draw distance is gameplay, not
horizon.

The actor table is found by name, so the same tool works on the 1.1.0, 1.2.1 and
1.4.3 builds without a version list.

`LoadRadius` is never shortened. It is only raised when the new display radius
would otherwise come within 20 m of it, which keeps the streaming margin the
game expects while adding the smallest possible amount of memory traffic.

Every scaled radius is also capped at **1 km** (`DisplayRadius` 1000,
`LoadRadius` 1050). The limit is the engine's internal actor heap, not the
graphics memory: pushing hundreds of props past 1 km fills the heap and the game
answers with back to back Panic Blood Moons. Actors that already sit above 1 km
in vanilla keep their own value, they are never pulled back, so a distant
mountain does not suddenly disappear.

The LOD band is widened by the same factor: `AreaMiddle0DistanceScale` goes from
the vanilla `5` to `6`, `7` or `8`, moving the middle band from 50 m to 60, 70
or 80 m. `ActorRadiusScale` and `ActorHeightScale` are left at `1.0`.

---

## The three presets

Each preset is written to its own mod folder, so you can compare them and keep
the one you like best.

| Preset | Folder | Static distance | Middle LOD |
| --- | --- | --- | --- |
| **Subtle** | `Draw Distance - Subtle (1.20x)` | ×1.20 | 60 m |
| **Balanced** | `Draw Distance - Balanced (1.35x)` | ×1.35 | 70 m |
| **Extended** | `Draw Distance - Extended (1.50x)` | ×1.50 | 80 m |

- **Subtle** adds a fifth more distance. It is aimed at 6 GB cards that need to
  hold a steady 60 FPS.
- **Balanced** is the recommended preset: the best balance between reach and
  performance, and the one preselected in the window.
- **Extended** adds half again the distance, up to the 1 km ceiling. It is aimed
  at 8 GB and above, and only worth it if Balanced already runs smooth.

Balanced is preselected on every machine, because the ceiling is the engine's
actor heap and not the graphics memory. The window still shows the detected
VRAM, as information only.

Folder names are part of the public contract: an update overwrites the same
folder with new contents, it never creates a second copy.

---

## What is left alone

- **Fog and sky.** `EnvPalette.pack.zs` and `CavePalette.pack.zs` belong to the
  Clarity Patcher and are never written by this tool.
- **Grass.** `totk.ini` and `Pack/Grass.pack.zs` are not touched, so grass
  density and `grass_range` stay exactly as you configured them.
- **Culling and terrain scenes.** `GameScene.Nin_NX_NVN.genvb.zs`, the TSCB
  data, the `.bcul` bounds, `CalcRadius`, `InstanceHeapSize` and the delete and
  unload offsets all keep their vanilla values.
- **Camera far plane.** It does not exist as a romfs value in this build, so
  there is nothing to raise here.

This means the mod stacks cleanly with Clarity and with the 6 GB memory patcher.

---

## Performance

The cost is memory bandwidth and VRAM, not CPU: the actors are drawn at the same
detail, only more of them stay inside the radius.

| Preset | Expected effect |
| --- | --- |
| Subtle | Small, usually under 0.2 GB extra |
| Balanced | Moderate, usually under 0.4 GB extra |
| Extended | Largest, usually under 0.6 GB extra |

Numbers vary with the region: Hyrule Field and the sky islands hold more
scenery than caves and shrines. If the game ever shows a Panic Blood Moon right
after a mod change, step down one preset. Do not combine two presets: enable one
at a time.

---

## Requirements

- Windows 10 or 11 (64-bit).
- Tears of the Kingdom PC recomp with the game files already extracted
  (`romfs/index.json` and `romfs/romfs.bin`).
- The game closed while the mod is generated.

No Python installation is required — the runtime is bundled in `python\`.

---

## Installation

### Windows

1. Download and extract `TotK_DrawDistance_Patcher_v1.0.0.zip` anywhere you like
   (for example `C:\TotK_DrawDistance_Patcher`). Avoid extracting inside the game
   folder.
2. Double-click **`run.bat`**. The window opens without a console.
3. If Windows SmartScreen shows a warning, choose **More info → Run anyway**
   (the app is a local script runner, not an installer).

That's it — nothing is copied into the game until you click **Generate mods**.

### Linux

1. Download and extract `TotK_DrawDistance_Patcher_v1.0.0_Linux_x86_64.tar.gz`.
2. Run `./run.sh` (or `bash run.sh`), select your game directory, generate your
   presets, and enable the mod in `F1 -> Mods`.

---

## Usage

1. **Close the game.** The tool refuses to write while `totk.exe` is running.
2. Open **`run.bat`** (Windows) or **`run.sh`** (Linux).
3. Check the **Game folder** field. It defaults to `C:\Zelda TotK`; use
   **Browse…** if your installation lives elsewhere. The status pill turns
   green when `romfs/index.json` and `romfs/romfs.bin` are found.
4. Tick the presets you want (Balanced is preselected) and leave
   **Also widen the LOD band** on unless you want the actor distances alone.
5. Click **Generate mods** and wait for the log to say *Done*.
6. Start the game and open the mod menu:
   **`F1` → `Mods`**.
7. Find the preset folder — `Draw Distance - Balanced (1.35x)`, for example —
   and **enable** it. If you generated more than one preset, enable the one you
   want and make sure it sits at the top of the order (the top mod wins when
   two change the same file).
8. Load a save and look at the horizon. Changing presets only requires
   generating another one and switching it in the same menu.

**Tip:** generate all three once and compare a dawn sky at Lookout Landing —
the difference between Subtle and Extended is obvious within seconds. You can
delete the folders of the presets you don't use.

---

## What the tool writes

```
<game>\mods\Draw Distance - Balanced (1.35x)\
  _draw_distance.json     marker that identifies the folder as ours
  manifest.tsv            path, size, SHA-256 and original SHA-256 of each file
  backup\20261207-143000\ previous files, dated
  romfs\RSDB\ActorInfo.Product.143.rstbl.byml.zs
  romfs\Pack\ResidentCommon.pack.zs
```

- `manifest.tsv` lists each generated file with its size, its SHA-256 and the
  SHA-256 of the original read from `romfs.bin`, so the result can be verified
  at any time.
- `backup\` appears from the second generation onward and keeps every version
  the tool replaced, with the date and time in the folder name.
- Nothing outside the preset's own folder is ever modified.

---

## Uninstalling

Delete the `Draw Distance - ...` folders inside `<game>\mods`. The
`mods_backup_draw_distance` folder only holds copies of old preset folders and
can be deleted as well. Nothing else was changed, so that is the whole
uninstall.

To remove the app itself, delete the `TotK_DrawDistance_Patcher` folder.

---

## Command line

The window is optional. From the project folder:

```bash
python src/draw_distance.py --generate --presets subtle,balanced --game "C:\Zelda TotK"
python src/draw_distance.py --generate --presets extended --no-lod
```

| Flag | Meaning |
| --- | --- |
| `--generate` | Write the mods without opening the window |
| `--presets` | Comma separated list: `subtle`, `balanced`, `extended` |
| `--game` | Folder with the game's `romfs` |
| `--no-lod` | Leave the LOD profiles alone |
| `--lang` | `en`, `pt` or `es` |
| `--selftest` | Run the tests in a temporary folder |
| `--smoke` | Open the window and close it again |

`--selftest` builds a synthetic game (RomFS, SARC archives, BYML v7 tables and
a zstd dictionary) in a temporary folder, generates all three presets and
verifies values, the manifest, the hashes and that no byte outside the float
fields changed. It needs nothing from the real game.

---

## Building from source

The app is plain Python 3.14; the only non-standard requirement is
`compression.zstd`, which ships with Python 3.14.

```bash
python src/draw_distance.py --selftest
python src/draw_distance.py --smoke
```

To rebuild the portable Windows distribution, run:

```powershell
powershell -ExecutionPolicy Bypass -File package.ps1
```

It copies a Python 3.14 runtime into `python\`, verifies `zstd` and `tkinter`,
and leaves the folder ready for `run.bat`. Use `-Python <folder>` to pick
another runtime and `-Force` to replace an existing one.

Source layout:

```
src/draw_distance.py  window, i18n, presets, safe writing
src/sarc.py           SARC archives, RomFS reader, zstd with the game dictionary
src/byml_v7.py        in-place BYML v7 reading and writing
src/vram.py           VRAM detection via DXGI
assets/icon.ico       window icon
assets/preview_*.png  in-app comparison shots
```

---

## Troubleshooting

**The mod does nothing in game.**
Check that the mod folder is enabled and that it sits inside `<game>\mods`.
Only one distance preset should be active at a time.

**Generation says the game is running.**
Close TotK. The tool also refuses to write when any program inside the game
folder is active, because a file could be locked mid-write.

**The folder already exists and is not mine.**
The tool only writes folders it created. Rename or remove the foreign folder
first, then generate again.

**Panic Blood Moons right after a mod change.**
The actor heap is full. Make sure only one distance preset is enabled, prefer
Balanced, and delete any `Draw Distance - Ultra (2.0x)` or
`Draw Distance - Balanced (1.65x)` folder left by the first release. The tool
moves those folders out of `mods` on its next run.

**The window opens without previews.**
The `assets` folder is missing or was moved. Re-extract the zip keeping the
folder structure.

---

## License

GNU Affero General Public License v3.0 or later — see [LICENSE](LICENSE).

`src/byml_v7.py` is a derived work of the Textures2K Patcher and remains under
the same license.

---

## More Tools for TotK PC Recomp

- [Zelda: Tears of the Kingdom Save Manager](https://github.com/TromptZ/Zelda-Tears-of-the-Kingdom-Save-Manager)
  — back up, restore and move your saves between installs and emulators.
- [TotK Clarity Patcher](https://github.com/TromptZ/TotK_Clarity_Patcher)
  — clearer skies, lighter fog, softer bloom, zero performance cost.
- [TotK 2K Texture Pack Patcher (6–8 GB VRAM)](https://gamebanana.com/tools/25209)
  — optimizes and downscales the 2K texture pack so GPUs with 6–8 GB of VRAM can run it smoothly without crashing.

---

*Not affiliated with Nintendo. Use at your own risk; always keep a backup of
your saves.*
