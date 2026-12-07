# Changelog

## v1.0.0

- Static scenery distances scaled in `RSDB/ActorInfo.Product.*.rstbl.byml.zs`,
  found by name so 1.1.0, 1.2.1 and 1.4.3 all work.
- Three presets, each in its own mod folder: Subtle (1.20x), Balanced (1.35x)
  and Extended (1.50x). Balanced is the recommended default.
- Hard ceiling of 1 km for scaled actors (`DisplayRadius` 1000,
  `LoadRadius` 1050). Actors that already sit above it keep their vanilla
  value, so long range scenery is never reduced.
- `LoadRadius` stays at least 20 m beyond `DisplayRadius` and is never
  shortened.
- Middle LOD band widened from 50 m to 60, 70 or 80 m through
  `AreaMiddle0DistanceScale` in `Pack/ResidentCommon.pack.zs`, optional.
- Only static categories are touched: enemies, NPCs, animals, weapons and event
  actors keep their vanilla distances.
- Fog, grass, `totk.ini`, culling data and the camera far plane are left alone.
- Preset folders of earlier builds are moved out of `mods` to
  `mods_backup_draw_distance` when the tool runs, so an old stronger preset
  cannot stay enabled by accident.
- Real in game screenshots as previews, cropped to 330x186.
- Triforce icon on a dark blue square, with dedicated 16 and 24 px versions for
  the title bar.
- English, Português (Brasil) and Español, detected from Windows and switchable
  in the window.
- Safe writes: read only game files, dated backups, atomic replace, SHA-256
  manifest, marker file, and no writing while the game is running.
- `--selftest` and `--smoke` included.
