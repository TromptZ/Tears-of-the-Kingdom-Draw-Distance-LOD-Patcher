"""TotK Draw Distance Patcher.

Raises the distance at which the game keeps static scenery alive and widens
the middle LOD band, writing straight into the game's own tables:

  * ``RSDB/ActorInfo.Product.<version>.rstbl.byml.zs``  -  the per actor
    ``DisplayRadius`` and ``LoadRadius`` of static map actors (terrain props,
    trees, rocks, ruins, caves).  The table is found by name, so the tool works
    on 1.1.0, 1.2.1 and 1.4.3 without a version list.
  * ``Pack/ResidentCommon.pack.zs``  -  the LOD profiles under
    ``Component/LODParam``.  Their ``AreaMiddle0DistanceScale`` (an s32, 5 in
    the vanilla game) widens the middle LOD band from 50 m to 70, 80 or 100 m.

Deliberate limits:

  * the camera far plane does not exist in this build's romfs and is not
    touched;
  * fog and sky palettes belong to the Clarity Patcher and are never written;
  * ``CalcRadius``, the delete and unload offsets, the culling data and the
    terrain scene files are left exactly as they are, so physics, push and
    streaming keep their original rules;
  * ``LoadRadius`` is always kept at least 20 m beyond ``DisplayRadius``.

Every table is patched in place: no node is added, moved or reserialised, and
the tool proves that only the four bytes of each float or int it meant to
change are different afterwards.
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import queue
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

try:                                  # Windows only; Linux has no wintypes.
    from ctypes import wintypes
except (ImportError, ValueError):     # pragma: no cover - depends on the OS
    wintypes = None

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import byml_v7
import sarc

NODE_ARRAY = byml_v7.NODE_ARRAY
NODE_DICT = byml_v7.NODE_DICT
NODE_DICT_REMAP = byml_v7.NODE_DICT_REMAP
NODE_STRING = byml_v7.NODE_STRING
NODE_BOOL = byml_v7.NODE_BOOL
NODE_F32 = byml_v7.NODE_F32
NODE_S32 = byml_v7.NODE_S32


def enable_dpi():
    """Enable per-monitor DPI awareness on Windows so Tkinter doesn't stretch."""
    if os.name != "nt":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # PROCESS_PER_MONITOR_DPI_AWARE
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def resource_path(rel):
    """A bundled file, from the sources or from a one-file PyInstaller build."""
    base = Path(getattr(sys, "_MEIPASS", HERE.parent))
    return base / rel


ASSETS_DIR = resource_path("assets")

VERSION = "1.0.0"
APP_NAME = "TotK Draw Distance Patcher"
STATE_NAME = "_draw_distance.json"
MANIFEST_NAME = "manifest.tsv"
DEFAULT_GAME_DIR = Path(r"C:\Zelda TotK" if os.name == "nt"
                        else "~/Zelda TotK").expanduser()
GAME_EXE = "totk.exe"

ACTOR_TABLE_PATTERN = re.compile(r"^RSDB/ActorInfo\.Product\.\d+\.rstbl\.byml\.zs$")
RESIDENT_PACK = "Pack/ResidentCommon.pack.zs"
LOD_PARAM_PREFIX = "Component/LODParam/"
LOD_FIELD = "AreaMiddle0DistanceScale"

# Static scenery only.  Enemies, NPCs, animals, weapons and event actors keep
# their own distances: they are gameplay, not the horizon.
STATIC_CATEGORIES = frozenset({
    "MapStatic", "MapMerged", "MapActive", "MapActiveNearOnly",
    "ObjectGeneral", "ObjectGeneralActive", "ObjectStatic", "ObjectImmortal",
    "Cave",
})

# The ceiling is the engine's internal actor heap, not the graphics memory: a
# radius past 1 km pulls enough actors to trigger Panic Blood Moons. Rows that
# already sit above the ceiling in vanilla keep their own value, they are never
# pulled back.
MAX_DISPLAY_RADIUS = 1000.0
MAX_LOAD_RADIUS = 1050.0
LOAD_MARGIN = 20.0        # LoadRadius stays at least this far beyond Display
LOD_NEAR_METERS = 10.0    # AreaNearDistance, vanilla
LOD_VANILLA_SCALE = 5     # AreaMiddle0DistanceScale, vanilla
SUPPORT_URL = "https://ko-fi.com/trompt"


class Preset(object):
    """One distance preset: a factor on the static actor radii."""

    def __init__(self, key, folder, factor):
        self.key = key
        self.folder = folder
        self.factor = factor

    @property
    def lod_scale(self):
        return max(LOD_VANILLA_SCALE + 1, int(round(LOD_VANILLA_SCALE * self.factor)))

    @property
    def lod_meters(self):
        return self.lod_scale * LOD_NEAR_METERS


# Folder names are public contract: they never change between versions.
PRESETS = [
    Preset("subtle", "Draw Distance - Subtle (1.20x)", 1.20),
    Preset("balanced", "Draw Distance - Balanced (1.35x)", 1.35),
    Preset("extended", "Draw Distance - Extended (1.50x)", 1.50),
]
PRESET_BY_KEY = {p.key: p for p in PRESETS}
RECOMMENDED_KEY = "balanced"

# Folders written by the first release. They are moved out of mods, because
# leaving a 1.65x or 2.0x preset enabled would keep the heap overflow.
LEGACY_FOLDERS = (
    "Draw Distance - Subtle (1.35x)",
    "Draw Distance - Balanced (1.65x)",
    "Draw Distance - Ultra (2.0x)",
)


# --------------------------------------------------------------------------- #
# languages
# --------------------------------------------------------------------------- #
TEXT = {
    "en": {
        "title": "TotK Draw Distance Patcher",
        "subtitle": "Farther scenery, wider LOD  -  version {version}",
        "vram": "Graphics memory: {size}",
        "vram_unknown": "Graphics memory not detected",
        "game_folder": "Game folder",
        "browse": "Browse...",
        "pill_no_folder": "No game folder selected",
        "pill_running": "Game is running - changes are blocked",
        "pill_closed": "Game is closed - ready",
        "hint_ready": "Ready",
        "hint_busy": "Working...",
        "hint_ok": "Done",
        "hint_error": "Needs attention",
        "presets": "Presets",
        "presets_help": "Pick the mods to generate.",
        "cap_help": "Trees, rocks, and ruins scale up to 1 km; distant landmarks stay unchanged.",
        "lod": "Also widen the LOD band",
        "lod_help": "Middle LOD band: 60, 70 or 80 m.",
        "preview": "Preview",
        "preview_help": "Vanilla on the left, the strongest selected preset on the right.",
        "preview_vanilla": "Vanilla",
        "preview_none": "Select a preset to preview",
        "generate": "Generate mods",
        "open_mods": "Open mods folder",
        "log": "Log",
        "view_log": "View details",
        "support_kofi": "Support on Ko-fi",
        "close": "Close",
        "failed_status": "Could not finish. Open the details.",
        "working": "Working...",
        "idle": "Ready.",
        "read_game": "Reading the game files (read only)...",
        "actor_read": "{path}: {rows} actors, {changed} adjusted, {capped} already long",
        "actor_done": "{path}: {fields} distance value(s) written",
        "lod_read": "Reading the LOD profiles (read only)...",
        "lod_done": "LOD profiles: {changed} of {tables} adjusted.",
        "backup": "The previous files were kept in {path}",
        "refuse_marker": "The folder {path} was not made by this tool; nothing was written there.",
        "legacy_moved": "Older preset folder moved out of mods: {name}",
        "written": "{name}: written ({size})",
        "done": "Done: {count} mod(s) written.",
        "failed": "Could not finish: {reason}",
        "game_running": "The game is running. Close TotK and try again.",
        "no_preset": "Pick at least one preset.",
        "no_game": "Choose the folder with the game's romfs first.",
        "not_ready": "This folder has no game files yet.",
        "no_actor_table": "This game version has no ActorInfo table.",
        "preset_subtle": "Subtle (1.20x)",
        "preset_subtle_help": "Light +20% reach, ideal for 6 GB GPUs and steady 60 FPS.",
        "preset_balanced": "Balanced (1.35x)",
        "preset_balanced_help": "Recommended balance between reach and performance.",
        "preset_extended": "Extended (1.50x)",
        "preset_extended_help": "Maximum reach up to 1 km, best on 8 GB+ GPUs.",
    },
    "pt": {
        "title": "TotK Draw Distance Patcher",
        "subtitle": "Cenário mais longe, LOD maior  -  versão {version}",
        "vram": "Memória de vídeo: {size}",
        "vram_unknown": "Memória de vídeo não detectada",
        "game_folder": "Pasta do jogo",
        "browse": "Procurar...",
        "pill_no_folder": "Nenhuma pasta do jogo selecionada",
        "pill_running": "O jogo está aberto - alterações bloqueadas",
        "pill_closed": "Jogo fechado - pronto",
        "hint_ready": "Pronto",
        "hint_busy": "Trabalhando...",
        "hint_ok": "Concluído",
        "hint_error": "Precisa de atenção",
        "presets": "Presets",
        "presets_help": "Escolha os mods a gerar.",
        "cap_help": "Árvores, rochas e ruínas vão até 1 km; marcos distantes permanecem iguais.",
        "lod": "Também ampliar a faixa de LOD",
        "lod_help": "Faixa de LOD do meio: 60, 70 ou 80 m.",
        "preview": "Prévia",
        "preview_help": "Original à esquerda, o preset mais forte selecionado à direita.",
        "preview_vanilla": "Original",
        "preview_none": "Selecione um preset para ver a prévia",
        "generate": "Gerar mods",
        "open_mods": "Abrir pasta de mods",
        "log": "Registro",
        "view_log": "Ver detalhes",
        "support_kofi": "Apoie no Ko-fi",
        "close": "Fechar",
        "failed_status": "Não foi possível concluir. Abra os detalhes.",
        "working": "Trabalhando...",
        "idle": "Pronto.",
        "read_game": "Lendo os arquivos do jogo (somente leitura)...",
        "actor_read": "{path}: {rows} atores, {changed} ajustados, {capped} já distantes",
        "actor_done": "{path}: {fields} valor(es) de distância gravados",
        "lod_read": "Lendo os perfis de LOD (somente leitura)...",
        "lod_done": "Perfis de LOD: {changed} de {tables} ajustados.",
        "backup": "Os arquivos anteriores foram guardados em {path}",
        "refuse_marker": "A pasta {path} não foi criada por esta ferramenta; nada foi gravado.",
        "legacy_moved": "Pasta de preset antiga movida para fora de mods: {name}",
        "written": "{name}: gravado ({size})",
        "done": "Concluído: {count} mod(s) gravado(s).",
        "failed": "Não foi possível concluir: {reason}",
        "game_running": "O jogo está aberto. Feche o TotK e tente de novo.",
        "no_preset": "Escolha pelo menos um preset.",
        "no_game": "Escolha primeiro a pasta com o romfs do jogo.",
        "not_ready": "Esta pasta ainda não tem os arquivos do jogo.",
        "no_actor_table": "Esta versão do jogo não tem a tabela ActorInfo.",
        "preset_subtle": "Sutil (1,20x)",
        "preset_subtle_help": "Alcance +20% leve, ideal para GPUs de 6 GB e 60 FPS estáveis.",
        "preset_balanced": "Equilibrado (1,35x)",
        "preset_balanced_help": "Recomendado: equilíbrio entre alcance visual e desempenho.",
        "preset_extended": "Estendido (1,50x)",
        "preset_extended_help": "Alcance máximo até 1 km, ideal para GPUs com 8 GB+.",
    },
    "es": {
        "title": "TotK Draw Distance Patcher",
        "subtitle": "Más distancia, LOD mayor  -  versión {version}",
        "vram": "Memoria de vídeo: {size}",
        "vram_unknown": "Memoria de vídeo no detectada",
        "game_folder": "Carpeta del juego",
        "browse": "Buscar...",
        "pill_no_folder": "Ninguna carpeta del juego seleccionada",
        "pill_running": "El juego está abierto - cambios bloqueados",
        "pill_closed": "Juego cerrado - listo",
        "hint_ready": "Listo",
        "hint_busy": "Trabajando...",
        "hint_ok": "Hecho",
        "hint_error": "Necesita atención",
        "presets": "Presets",
        "presets_help": "Elige los mods que se van a generar.",
        "cap_help": "Árboles, rocas y ruinas llegan hasta 1 km; puntos lejanos siguen igual.",
        "lod": "También ampliar la banda LOD",
        "lod_help": "Banda LOD media: 60, 70 u 80 m.",
        "preview": "Vista previa",
        "preview_help": "Original a la izquierda, el preset más fuerte a la derecha.",
        "preview_vanilla": "Original",
        "preview_none": "Selecciona un preset para ver la vista previa",
        "generate": "Generar mods",
        "open_mods": "Abrir carpeta de mods",
        "log": "Registro",
        "view_log": "Ver detalles",
        "support_kofi": "Apoya en Ko-fi",
        "close": "Cerrar",
        "failed_status": "No se pudo terminar. Abre los detalles.",
        "working": "Trabajando...",
        "idle": "Listo.",
        "read_game": "Leyendo los archivos del juego (solo lectura)...",
        "actor_read": "{path}: {rows} actores, {changed} ajustados, {capped} ya lejanos",
        "actor_done": "{path}: {fields} valor(es) de distancia escritos",
        "lod_read": "Leyendo los perfiles de LOD (solo lectura)...",
        "lod_done": "Perfiles de LOD: {changed} de {tables} ajustados.",
        "backup": "Los archivos anteriores se guardaron en {path}",
        "refuse_marker": "La carpeta {path} no fue creada por esta herramienta; no se escribió nada.",
        "legacy_moved": "Carpeta de preset antigua movida fuera de mods: {name}",
        "written": "{name}: escrito ({size})",
        "done": "Hecho: {count} mod(s) escrito(s).",
        "failed": "No se pudo terminar: {reason}",
        "game_running": "El juego está abierto. Cierra TotK e inténtalo de nuevo.",
        "no_preset": "Elige al menos un preset.",
        "no_game": "Elige primero la carpeta con el romfs del juego.",
        "not_ready": "Esta carpeta todavía no tiene los archivos del juego.",
        "no_actor_table": "Esta versión del juego no tiene la tabla ActorInfo.",
        "preset_subtle": "Sutil (1,20x)",
        "preset_subtle_help": "Alcance +20% ligero, ideal para GPUs de 6 GB y 60 FPS estables.",
        "preset_balanced": "Equilibrado (1,35x)",
        "preset_balanced_help": "Recomendado: equilibrio entre alcance visual y rendimiento.",
        "preset_extended": "Extendido (1,50x)",
        "preset_extended_help": "Alcance máximo hasta 1 km, ideal para GPUs con 8 GB+.",
    },
}

LANGUAGES = (("en", "English"), ("pt", "Português (Brasil)"), ("es", "Español"))


class Lang(object):
    """The words of the window, in one language."""

    def __init__(self, code="en"):
        self.code = code if code in TEXT else "en"
        self.words = TEXT[self.code]

    def t(self, key, **kwargs):
        text = self.words.get(key) or TEXT["en"].get(key, key)
        if kwargs:
            try:
                return text.format(**kwargs)
            except (KeyError, IndexError):
                return text
        return text


def detect_language():
    """The language of Windows, or the locale of a Linux desktop."""
    if os.name != "nt":
        locale = (os.environ.get("LC_ALL") or os.environ.get("LANG") or "").lower()
        if locale.startswith("pt"):
            return "pt"
        if locale.startswith("es"):
            return "es"
        return "en"
    try:
        langid = ctypes.windll.kernel32.GetUserDefaultUILanguage()
    except Exception:
        return "en"
    primary = langid & 0x3FF
    if primary == 0x16:          # Portuguese
        return "pt"
    if primary == 0x0A:          # Spanish
        return "es"
    return "en"


# --------------------------------------------------------------------------- #
# the game must not run while we write
# --------------------------------------------------------------------------- #
TH32CS_SNAPPROCESS = 0x00000002
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


if wintypes is not None:

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]


def _process_image(kernel32, pid):
    """The full path of a running process, or None when Windows hides it."""
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD)]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        size = wintypes.DWORD(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return buffer.value
        return None
    finally:
        kernel32.CloseHandle(handle)


def _inside(image, folder):
    """True when the process image is a file inside folder."""
    try:
        image_path = Path(image).resolve()
        folder_path = Path(folder).resolve()
        return image_path == folder_path or folder_path in image_path.parents
    except Exception:
        return False


def process_is_running(exe_name=GAME_EXE, game_dir=None):
    """True when the game, or any program running from game_dir, is active."""
    if os.name != "nt":
        return False
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if snapshot in (None, wintypes.HANDLE(-1).value):
            return False
        own_pid = os.getpid()
        wanted = exe_name.lower()
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            if not kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
                return False
            while True:
                if entry.szExeFile.lower() == wanted:
                    return True
                if game_dir and entry.th32ProcessID != own_pid:
                    image = _process_image(kernel32, entry.th32ProcessID)
                    if image and _inside(image, game_dir):
                        return True
                if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                    return False
        finally:
            kernel32.CloseHandle(snapshot)
    except Exception:
        return False


# --------------------------------------------------------------------------- #
# the maths of a preset
# --------------------------------------------------------------------------- #
class ActorResult(object):
    def __init__(self):
        self.rows = 0
        self.eligible = 0
        self.changed = 0
        self.fields = 0
        self.skipped = 0
        self.capped = 0
        self.max_display = 0.0


def read_array(table, off):
    """[(index, type, value, value_offset)] with the 4 byte value table aligned.

    ``BymlV7.array`` reads the value table straight after the type bytes; the
    game aligns it to four bytes, so this copy does the same.
    """
    count = table.u24(off + 1)
    base = off + 4
    types = [table.data[base + index] for index in range(count)]
    value_base = base + count
    while value_base % 4:
        value_base += 1
    return [(index, types[index], table.u32(value_base + index * 4),
             value_base + index * 4) for index in range(count)]


def iter_actor_rows(table):
    """Yield the fields of every row of an ActorInfo table."""
    strings = table.table(table.str_off) if table.str_off else []
    for _i, node_type, node_off, _slot in read_array(table, table.root_off):
        if node_type not in (NODE_DICT, NODE_DICT_REMAP):
            continue
        row = {}
        for key, value_type, value, value_off in table.entries(node_off):
            if key == "Category" and value_type == NODE_STRING:
                row["Category"] = strings[value] if value < len(strings) else None
            elif key == "DisplayRadius" and value_type == NODE_F32:
                row["DisplayRadius"] = struct.unpack_from("<f", table.data, value_off)[0]
                row["_display_off"] = value_off
            elif key == "LoadRadius" and value_type == NODE_F32:
                row["LoadRadius"] = struct.unpack_from("<f", table.data, value_off)[0]
                row["_load_off"] = value_off
            elif key == "IsFarActor" and value_type == NODE_BOOL:
                row["IsFarActor"] = bool(value)
        yield row


def diff_positions(before, after, chunk=4096):
    """Every byte index that differs between two equal sized buffers."""
    out = []
    for start in range(0, len(before), chunk):
        a = before[start:start + chunk]
        b = after[start:start + chunk]
        if a != b:
            out.extend(start + i for i, (x, y) in enumerate(zip(a, b)) if x != y)
    return out


def patch_actor_bytes(raw, factor):
    """Scale the static actor radii in place; returns (bytes, ActorResult)."""
    data = bytearray(raw)
    table = byml_v7.BymlV7(data)
    if data[table.root_off] != NODE_ARRAY:
        raise byml_v7.BymlError("the actor table is not a list")
    result = ActorResult()
    result.rows = len(read_array(table, table.root_off))
    allowed = set()
    expected = []
    for row in iter_actor_rows(table):
        category = row.get("Category")
        if category not in STATIC_CATEGORIES:
            continue
        display = row.get("DisplayRadius")
        load = row.get("LoadRadius")
        if display is None or load is None or display <= 0.0 or load <= 0.0:
            result.skipped += 1
            continue
        result.eligible += 1
        new_display = max(display, min(display * factor, MAX_DISPLAY_RADIUS))
        if new_display == display:
            result.capped += 1
        # The load radius only follows when the display radius catches up with
        # it: streaming keeps its vanilla range, memory stays predictable. It is
        # never shortened, and the same ceiling applies to the growth.
        wanted_load = max(load, new_display + LOAD_MARGIN)
        new_load = max(load, min(wanted_load, MAX_LOAD_RADIUS))
        if new_display <= display and new_load <= load:
            continue
        display_off = row["_display_off"]
        load_off = row["_load_off"]
        wrote_load = new_load != load
        struct.pack_into("<f", data, display_off, new_display)
        allowed.update(range(display_off, display_off + 4))
        expected.append((display_off, new_display))
        if wrote_load:
            struct.pack_into("<f", data, load_off, new_load)
            allowed.update(range(load_off, load_off + 4))
            expected.append((load_off, new_load))
        result.changed += 1
        result.fields += 1 + int(wrote_load)
        result.max_display = max(result.max_display, new_display)

    diffs = diff_positions(raw, data)
    stray = [pos for pos in diffs if pos not in allowed]
    if stray:
        raise byml_v7.BymlError(f"the actor table changed outside the radii at {stray[:4]}")
    for offset, want in expected:
        got = struct.unpack_from("<f", data, offset)[0]
        if abs(got - want) > max(1e-3, abs(want) * 1e-6):
            raise byml_v7.BymlError(f"the radius at {offset} reads {got}, expected {want}")
    return bytes(data), result


class LodResult(object):
    def __init__(self):
        self.tables = 0
        self.changed = 0
        self.before = LOD_VANILLA_SCALE
        self.after = LOD_VANILLA_SCALE


def patch_lod_bytes(raw, target):
    """Set AreaMiddle0DistanceScale in place; (bytes or None, old, new)."""
    data = bytearray(raw)
    table = byml_v7.BymlV7(data)
    if data[table.root_off] not in (NODE_DICT, NODE_DICT_REMAP):
        return None, None, None
    for key, value_type, _value, value_off in table.entries(table.root_off):
        if key != LOD_FIELD or value_type != NODE_S32:
            continue
        old = struct.unpack_from("<i", data, value_off)[0]
        if old == target:
            return None, old, target
        struct.pack_into("<i", data, value_off, target)
        check = struct.unpack_from("<i", data, value_off)[0]
        if check != target:
            raise byml_v7.BymlError("the LOD field could not be written")
        return bytes(data), old, target
    return None, None, None


# --------------------------------------------------------------------------- #
# reading and writing the game files
# --------------------------------------------------------------------------- #
def recompress(romfs, original, payload):
    """Recompress a file exactly the way the game stores it."""
    from compression import zstd
    info = zstd.get_frame_info(original)
    if info.dictionary_id:
        dictionary = romfs.dictionaries().get(info.dictionary_id)
        if dictionary is None:
            raise sarc.RomfsError(
                f"the file needs dictionary {info.dictionary_id}, which the game does not have")
        return romfs.compress(payload, dictionary, level=15)
    packed = zstd.compress(payload, level=15)
    if zstd.decompress(packed) != payload:
        raise sarc.RomfsError("the compressed file did not come back the same")
    return packed


def find_actor_tables(romfs):
    """Every ActorInfo table of this build, whatever its product number."""
    return sorted(path for path in romfs.files if ACTOR_TABLE_PATTERN.match(path))


def build_actor_patch(romfs, path, preset):
    """(patched bytes or None, original bytes, ActorResult)."""
    original = romfs.read(path)
    data = romfs.decompress(original)
    patched, result = patch_actor_bytes(data, preset.factor)
    if result.changed == 0:
        return None, original, result
    return recompress(romfs, original, patched), original, result


def build_lod_patch(romfs, preset):
    """(patched bytes or None, original bytes, LodResult)."""
    result = LodResult()
    original = romfs.read(RESIDENT_PACK)
    data = romfs.decompress(original)
    archive = sarc.SarcArchive(data)
    replacements = {}
    for name, payload in archive.members():
        if not (name.startswith(LOD_PARAM_PREFIX) and name.endswith(".bgyml")):
            continue
        result.tables += 1
        new_payload, old, new = patch_lod_bytes(payload, preset.lod_scale)
        if new_payload is None:
            continue
        if old is not None:
            result.before = old
        result.after = new
        replacements[name] = new_payload
        result.changed += 1
    if not replacements:
        return None, original, result
    patched = archive.patch_members(replacements)
    return recompress(romfs, original, patched), original, result


# --------------------------------------------------------------------------- #
# writing files safely
# --------------------------------------------------------------------------- #
def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        while True:
            chunk = handle.read(1 << 20)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def atomic_write(path, data):
    """Write data to path without ever leaving half a file behind."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    if hashlib.sha256(tmp.read_bytes()).hexdigest() != hashlib.sha256(data).hexdigest():
        try:
            tmp.unlink()
        except OSError:
            pass
        raise IOError("the file could not be written completely")
    os.replace(tmp, path)


def backup_file(path, root):
    """Keep the file that is about to be replaced, with the date and time."""
    path = Path(path)
    root = Path(root)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = root / stamp / path.name
    if target.exists():
        number = 2
        while (root / stamp / f"{path.stem}-{number}{path.suffix}").exists():
            number += 1
        target = root / stamp / f"{path.stem}-{number}{path.suffix}"
    atomic_write(target, path.read_bytes())
    return target.parent


def human_size(size):
    size = float(size)
    for unit in ("B", "KB", "MB"):
        if size < 1024 or unit == "MB":
            if unit == "B":
                return f"{int(size)} {unit}"
            return f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{size:.1f} MB"


# --------------------------------------------------------------------------- #
# the mod folders
# --------------------------------------------------------------------------- #
def mod_root(game_dir):
    return Path(game_dir) / "mods"


def marker_path(mod_dir):
    return Path(mod_dir) / STATE_NAME


def read_marker(mod_dir):
    path = marker_path(mod_dir)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_bytes().decode("utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def check_mod_folder(mod_dir, lang):
    """Make sure we may write in this folder; raise when we may not."""
    mod_dir = Path(mod_dir)
    if not mod_dir.exists():
        return None
    if not mod_dir.is_dir():
        raise IOError(lang.t("refuse_marker", path=str(mod_dir)))
    marker = read_marker(mod_dir)
    if marker is None:
        raise IOError(lang.t("refuse_marker", path=str(mod_dir)))
    return marker


def write_marker(mod_dir, preset, files, lang):
    marker = {
        "tool": APP_NAME,
        "tool_version": VERSION,
        "state_format": 1,
        "preset": preset.key,
        "factor": preset.factor,
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        "files": files,
    }
    data = (json.dumps(marker, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    atomic_write(marker_path(mod_dir), data)


def write_manifest(mod_dir, rows):
    """manifest.tsv: the path, size and hashes of every file of the mod."""
    lines = [f"# path\tsize\tsha256\toriginal_sha256 ({APP_NAME} {VERSION})"]
    for rel, size, sha, original in rows:
        lines.append(f"{rel}\t{size}\t{sha}\t{original}")
    data = ("\n".join(lines) + "\n").encode("utf-8")
    atomic_write(Path(mod_dir) / MANIFEST_NAME, data)


def retire_legacy(game_dir, lang=None, log=None):
    """Move the preset folders of earlier versions out of the mods folder.

    The first release shipped 1.65x and 2.0x folders. Leaving one of them
    enabled keeps the actor heap overflow that this version fixes, so they are
    moved to a dated folder next to mods instead of being deleted.
    """
    lang = lang or Lang("en")
    log = log or (lambda text: None)
    stale = []
    for folder in LEGACY_FOLDERS:
        path = mod_root(game_dir) / folder
        marker = read_marker(path)
        if marker and marker.get("tool") == APP_NAME:
            stale.append(path)
    if not stale:
        return []
    target_root = Path(game_dir) / "mods_backup_draw_distance" / time.strftime("%Y%m%d-%H%M%S")
    target_root.mkdir(parents=True, exist_ok=True)
    moved = []
    for path in stale:
        try:
            shutil.move(str(path), str(target_root / path.name))
        except OSError as exc:
            raise IOError(lang.t("failed", reason=str(exc)))
        moved.append(path.name)
        log(lang.t("legacy_moved", name=path.name))
    return moved


# --------------------------------------------------------------------------- #
# the work itself
# --------------------------------------------------------------------------- #
def _write_target(mod_dir, rel, packed, original, rows, files, log, lang):
    target = Path(mod_dir).joinpath(*rel.split("/"))
    if target.is_file():
        kept = backup_file(target, Path(mod_dir) / "backup")
        log(lang.t("backup", path=str(kept)))
    atomic_write(target, packed)
    rows.append((rel, len(packed), sarc.sha256(packed), sarc.sha256(original)))
    files.append(rel)
    log(lang.t("written", name=rel, size=human_size(len(packed))))


def generate(game_dir, presets, lod=True, lang=None, log=None):
    """Write the mods of presets; returns the folders that were written."""
    lang = lang or Lang("en")
    log = log or (lambda text: None)
    game_dir = Path(game_dir)
    romfs_dir = game_dir / "romfs"
    if not (romfs_dir / "index.json").is_file():
        raise IOError(lang.t("not_ready"))
    romfs = sarc.Romfs(str(romfs_dir))
    written = []
    try:
        log(lang.t("read_game"))
        actor_paths = find_actor_tables(romfs)
        if not actor_paths:
            raise IOError(lang.t("no_actor_table"))
        retire_legacy(game_dir, lang, log)
        with_lod = bool(lod and romfs.has(RESIDENT_PACK))
        for preset in presets:
            mod_dir = mod_root(game_dir) / preset.folder
            previous = check_mod_folder(mod_dir, lang)
            mod_dir.mkdir(parents=True, exist_ok=True)
            planned = [f"romfs/{path}" for path in actor_paths]
            if with_lod:
                planned.append(f"romfs/{RESIDENT_PACK}")
            write_marker(mod_dir, preset, planned, lang)

            rows = []
            files = []
            for actor_path in actor_paths:
                patched, original, result = build_actor_patch(romfs, actor_path, preset)
                log(lang.t("actor_read", path=actor_path, rows=result.rows,
                           changed=result.changed, capped=result.capped))
                if patched is None:
                    continue
                rel = f"romfs/{actor_path}"
                _write_target(mod_dir, rel, patched, original, rows, files, log, lang)
                log(lang.t("actor_done", path=actor_path, fields=result.fields))

            if with_lod:
                log(lang.t("lod_read"))
                patched, original, result = build_lod_patch(romfs, preset)
                log(lang.t("lod_done", changed=result.changed, tables=result.tables))
                if patched is not None:
                    rel = f"romfs/{RESIDENT_PACK}"
                    _write_target(mod_dir, rel, patched, original, rows, files, log, lang)

            if not rows:
                continue
            for rel in (previous or {}).get("files") or []:
                if rel in files or not rel.startswith("romfs/"):
                    continue
                target = mod_dir.joinpath(*rel.split("/"))
                if target.is_file():
                    backup_file(target, mod_dir / "backup")
                    target.unlink()
            write_manifest(mod_dir, rows)
            write_marker(mod_dir, preset, files, lang)
            written.append(preset.folder)
    finally:
        romfs.close()
    return written


def resolve_game(selected):
    """The folder with the mods and the folder with the romfs."""
    selected = Path(selected).resolve()
    if (selected / "index.json").is_file():
        return selected.parent, selected
    return selected, selected / "romfs"


def game_ready(selected):
    if not selected:
        return False
    romfs_dir = Path(selected) / "romfs"
    if not (romfs_dir / "index.json").is_file():
        romfs_dir = Path(selected)
    return ((romfs_dir / "index.json").is_file()
            and (romfs_dir / "romfs.bin").is_file())


def gpu_memory():
    """(bytes, source) of the largest dedicated GPU, or (None, None)."""
    try:
        import vram
        return vram.detect()
    except Exception:
        return None, None


def suggest_preset_key(vram_bytes=None):
    """Balanced for every GPU: the limit is the actor heap, not the memory."""
    return RECOMMENDED_KEY


# --------------------------------------------------------------------------- #
# the window
# --------------------------------------------------------------------------- #
BG = "#F3F3F3"
CARD = "#FFFFFF"
BORDER = "#E3E3E3"
TEXT_COLOR = "#1B1B1B"
MUTED = "#6B6B6B"
ACCENT = "#0F6CBD"
ACCENT_ACTIVE = "#0C5AA0"
ACCENT_DISABLED = "#A8C6E2"
SUCCESS = "#0F7B0F"
DANGER = "#C42B1C"
SPI_GETWORKAREA = 0x0030
PAD_TOP = 10
PAD_BOTTOM = 8
PREVIEW_W = 330
PREVIEW_H = 186


def work_area():
    """The visible work area on Windows (SystemParametersInfoW, SPI_GETWORKAREA)."""

    class RECT(ctypes.Structure):
        _fields_ = [("left", ctypes.c_long),
                    ("top", ctypes.c_long),
                    ("right", ctypes.c_long),
                    ("bottom", ctypes.c_long)]

    try:
        user32 = ctypes.windll.user32
        rect = RECT()
        if user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0) == 0:
            return None
        return (rect.left, rect.top, rect.right, rect.bottom)
    except Exception:
        return None


def pick_font(root):
    """Segoe UI Variable Text when Windows has it, otherwise Segoe UI."""
    from tkinter import font as tkfont
    try:
        families = set(tkfont.families(root))
    except Exception:
        return "Segoe UI"
    for name in ("Segoe UI Variable Text", "Segoe UI", "Tahoma"):
        if name in families:
            return name
    return "TkDefaultFont"


def make_styles(root, font=None):
    from tkinter import ttk
    font = font or pick_font(root)
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except Exception:
        pass
    style.configure(".", background=BG, foreground=TEXT_COLOR, font=(font, 10))
    style.configure("App.TFrame", background=BG)
    style.configure("TFrame", background=BG)
    style.configure("Card.TFrame", background=CARD)
    style.configure("TLabel", background=BG, foreground=TEXT_COLOR, font=(font, 10))
    style.configure("Card.TLabel", background=CARD, foreground=TEXT_COLOR,
                    font=(font, 10))
    style.configure("Muted.TLabel", background=CARD, foreground=MUTED, font=(font, 9))
    style.configure("MutedCard.TLabel", background=CARD, foreground=MUTED, font=(font, 9))
    style.configure("Section.TLabel", background=CARD, foreground=TEXT_COLOR,
                    font=(font, 11, "bold"))
    style.configure("Status.TLabel", background=BG, foreground=MUTED, font=(font, 9))
    style.configure("Link.TLabel", background=BG, foreground=ACCENT,
                    font=(font, 9, "underline"))
    style.map("Link.TLabel", foreground=[("active", ACCENT_ACTIVE)])
    style.configure("Title.TLabel", background=BG, foreground=TEXT_COLOR,
                    font=(font, 19, "bold"))
    style.configure("Subtitle.TLabel", background=BG, foreground=MUTED, font=(font, 10))

    style.configure("Path.TEntry", fieldbackground="#FAFAFA", foreground=TEXT_COLOR,
                    bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER,
                    insertcolor=TEXT_COLOR, padding=(8, 7))
    style.map("Path.TEntry", bordercolor=[("focus", ACCENT)],
              lightcolor=[("focus", ACCENT)], darkcolor=[("focus", ACCENT)])

    style.configure("Accent.TButton", background=ACCENT, foreground="#FFFFFF",
                    bordercolor=ACCENT, focuscolor=ACCENT, relief="flat",
                    padding=(18, 10), font=(font, 10, "bold"))
    style.map("Accent.TButton",
              background=[("disabled", ACCENT_DISABLED), ("pressed", ACCENT_ACTIVE),
                          ("active", ACCENT_ACTIVE)],
              foreground=[("disabled", "#F4F4F4")],
              bordercolor=[("disabled", ACCENT_DISABLED)])
    style.configure("Secondary.TButton", background="#FBFBFB", foreground=TEXT_COLOR,
                    bordercolor="#D9D9D9", lightcolor="#FBFBFB", darkcolor="#FBFBFB",
                    focuscolor="#D9D9D9", relief="solid", borderwidth=1,
                    padding=(16, 9), font=(font, 10))
    style.map("Secondary.TButton",
              background=[("disabled", "#F7F7F7"), ("pressed", "#EDEDED"),
                          ("active", "#F2F2F2")],
              foreground=[("disabled", "#A0A0A0")],
              bordercolor=[("disabled", "#ECECEC")])
    style.configure("TButton", font=(font, 10), padding=(12, 7))

    style.configure("Card.TCheckbutton", background=CARD, foreground=TEXT_COLOR,
                    font=(font, 10), focuscolor=CARD)
    style.map("Card.TCheckbutton", background=[("active", CARD)])
    style.configure("TCheckbutton", background=CARD, foreground=TEXT_COLOR,
                    font=(font, 10))
    style.configure("Card.TCombobox", fieldbackground="#FFFFFF", background="#FFFFFF",
                    foreground=TEXT_COLOR, arrowcolor=MUTED, bordercolor=BORDER,
                    lightcolor=BORDER, darkcolor=BORDER, padding=(8, 6),
                    font=(font, 10))
    style.map("Card.TCombobox",
              fieldbackground=[("readonly", "#FFFFFF")],
              foreground=[("readonly", TEXT_COLOR)],
              selectbackground=[("readonly", "#FFFFFF")],
              selectforeground=[("readonly", TEXT_COLOR)],
              bordercolor=[("focus", ACCENT)],
              lightcolor=[("focus", ACCENT)],
              darkcolor=[("focus", ACCENT)])

    style.configure("Horizontal.TProgressbar", background=ACCENT,
                    troughcolor="#E6E6E6", bordercolor="#E6E6E6",
                    borderwidth=0, thickness=8)
    style.configure("TSeparator", background=BORDER)
    return style


def build_kofi_fallback_image():
    """Build a 22x22 Ko-fi badge icon in memory (pure Python, no deps)."""
    try:
        import tkinter as tk
        root = tk.Tk()
        root.withdraw()
        img = tk.PhotoImage(width=22, height=22)
        root.destroy()
        return img
    except Exception:
        return None


class DrawDistanceApp(object):
    """The window: pick a folder, pick the presets, write the mods."""

    def __init__(self, lang_code=None, game_dir=None):
        import tkinter as tk
        from tkinter import ttk

        enable_dpi()
        self.tk = tk
        self.ttk = ttk
        self.lang = Lang(lang_code or detect_language())
        self.root = tk.Tk()
        self.root.title(f"{APP_NAME} {VERSION}")
        self.root.configure(background=BG)
        self.root.minsize(960, 560)
        self.root.geometry("1040x660")
        self.font_family = pick_font(self.root)
        make_styles(self.root, self.font_family)

        icon = ASSETS_DIR / "icon.ico"
        if icon.is_file():
            try:
                self.root.iconbitmap(default=str(icon))
            except Exception:
                pass

        kofi_path = ASSETS_DIR / "kofi.png"
        self.kofi_icon = None
        if kofi_path.is_file():
            try:
                self.kofi_icon = tk.PhotoImage(file=str(kofi_path))
            except Exception:
                self.kofi_icon = build_kofi_fallback_image()
        else:
            self.kofi_icon = build_kofi_fallback_image()

        self.vram_bytes, self.vram_source = gpu_memory()
        self.suggested_key = suggest_preset_key(self.vram_bytes)

        self.game_var = tk.StringVar(value=str(game_dir or DEFAULT_GAME_DIR))
        self.lang_var = tk.StringVar()
        self.preset_vars = {
            preset.key: tk.BooleanVar(value=(preset.key == self.suggested_key))
            for preset in PRESETS
        }
        self.lod_var = tk.BooleanVar(value=True)
        self.queue = queue.Queue()
        self.log_lines = []
        self.log_window = None
        self.log_text = None
        self.status_kind = "info"
        self.busy = False
        self.worker_done = False
        self.worker_error = None
        self._pill_check_at = 0.0

        self._build()
        self._retranslate()
        self.game_var.trace_add("write", lambda *args: self._update_game_status())
        self._fit_to_screen()
        self._poll_id = self.root.after(120, self._poll)

    def _fit_to_screen(self):
        """Keep the window inside the visible work area, no clipping."""
        try:
            self.root.update_idletasks()
            area = work_area()
            if area is None:
                self.root.geometry("1040x660")
                return
            left, top, right, bottom = area
            margin = 20
            usable_w = (right - left) - 2 * margin
            usable_h = (bottom - top) - 2 * margin
            need = int(self.root.winfo_reqheight())
            need_w = int(self.root.winfo_reqwidth())
            width = min(max(need_w, 1040), usable_w)
            height = min(max(need, 640), usable_h)
            self.root.minsize(960, 540)
            x = left + max(0, (usable_w - width) // 2)
            y = top + max(0, (usable_h - height) // 2)
            self.root.geometry(f"{width}x{height}+{x}+{y}")
        except Exception:
            pass

    # -- layout -----------------------------------------------------------
    def _guess_game_dir(self):
        return DEFAULT_GAME_DIR

    def _build(self):
        ttk = self.ttk
        root = self.root
        root.columnconfigure(0, weight=1)
        root.rowconfigure(0, weight=1)

        outer = ttk.Frame(root, style="App.TFrame",
                          padding=(14, PAD_TOP, 14, PAD_BOTTOM))
        outer.grid(row=0, column=0, sticky="nsew")
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(2, weight=1)

        head = ttk.Frame(outer, style="App.TFrame")
        head.grid(row=0, column=0, sticky="ew")
        head.columnconfigure(0, weight=1)
        self.title_label = ttk.Label(head, style="Title.TLabel", anchor="w")
        self.title_label.grid(row=0, column=0, sticky="w")
        self.language_box = ttk.Combobox(head, state="readonly", width=20,
                                         textvariable=self.lang_var,
                                         style="Card.TCombobox")
        self.language_box.grid(row=0, column=1, rowspan=2, sticky="ne",
                               padx=(12, 0), pady=(2, 0))
        self.language_box.bind("<<ComboboxSelected>>", self._language_changed)
        self.subtitle_label = ttk.Label(head, style="Subtitle.TLabel", anchor="w")
        self.subtitle_label.grid(row=1, column=0, sticky="w", pady=(2, 0))

        self._build_path_card(outer, 1)

        body = ttk.Frame(outer, style="App.TFrame")
        body.grid(row=2, column=0, sticky="nsew", pady=(10, 0))
        body.columnconfigure(0, weight=1, minsize=300)
        body.columnconfigure(1, weight=0)
        body.rowconfigure(0, weight=1)
        self._build_presets_card(body, 0, 0)
        self._build_preview_card(body, 0, 1)

        self._build_actions_card(outer, 3)
        self._build_status_bar(outer, 4)

        self.root.protocol("WM_DELETE_WINDOW", self.close)

    def _card(self, parent):
        return self.tk.Frame(parent, bg=CARD, highlightbackground=BORDER,
                             highlightthickness=1)

    def _card_body(self, card, padding=(16, 12)):
        inner = self.ttk.Frame(card, style="Card.TFrame", padding=padding)
        inner.grid(row=0, column=0, sticky="nsew")
        inner.columnconfigure(0, weight=1)
        card.columnconfigure(0, weight=1)
        card.rowconfigure(0, weight=1)
        return inner

    def _build_path_card(self, parent, row):
        ttk = self.ttk
        self.card_game = self._card(parent)
        self.card_game.grid(row=row, column=0, sticky="ew", pady=(12, 0))
        inner = self._card_body(self.card_game)
        self.label_game = ttk.Label(inner, style="Muted.TLabel")
        self.label_game.grid(row=0, column=0, columnspan=2, sticky="w")
        self.game_entry = ttk.Entry(inner, textvariable=self.game_var,
                                    style="Path.TEntry")
        self.game_entry.grid(row=1, column=0, sticky="ew", padx=(0, 8), pady=(6, 0))
        self.browse_button = ttk.Button(inner, command=self.browse,
                                        style="Secondary.TButton")
        self.browse_button.grid(row=1, column=1, sticky="e", pady=(6, 0))

        pill = ttk.Frame(inner, style="Card.TFrame")
        pill.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        self.pill_dot = self.tk.Canvas(pill, width=10, height=10, bg=CARD,
                                       highlightthickness=0)
        self.pill_dot.pack(side="left")
        self.pill_id = self.pill_dot.create_oval(1, 1, 9, 9, fill=MUTED, outline="")
        self.pill_label = ttk.Label(pill, style="Muted.TLabel")
        self.pill_label.pack(side="left", padx=(8, 0))
        self.pill_detail = ttk.Label(pill, style="Muted.TLabel", anchor="e")
        self.pill_detail.pack(side="right")

    def _build_presets_card(self, parent, row, column=0):
        ttk = self.ttk
        self.card_presets = self._card(parent)
        self.card_presets.grid(row=row, column=column, sticky="nsew", padx=(0, 4))
        inner = self._card_body(self.card_presets, (16, 8))
        head = ttk.Frame(inner, style="Card.TFrame")
        head.grid(row=0, column=0, sticky="ew")
        head.columnconfigure(0, weight=1)
        self.label_presets = ttk.Label(head, style="Section.TLabel")
        self.label_presets.grid(row=0, column=0, sticky="w")
        self.presets_help = ttk.Label(head, style="MutedCard.TLabel")
        self.presets_help.grid(row=0, column=1, sticky="e", padx=(8, 0))
        ttk.Separator(inner, orient="horizontal").grid(row=1, column=0, sticky="ew",
                                                       pady=(6, 5))
        self.preset_checks = {}
        next_row = 2
        for preset in PRESETS:
            frame = ttk.Frame(inner, style="Card.TFrame")
            frame.grid(row=next_row, column=0, sticky="ew", pady=(2, 0))
            frame.columnconfigure(0, weight=1)
            check = ttk.Checkbutton(frame, variable=self.preset_vars[preset.key],
                                    style="Card.TCheckbutton",
                                    command=self._update_preview)
            check.grid(row=0, column=0, sticky="w")
            help_label = ttk.Label(frame, style="MutedCard.TLabel", wraplength=270)
            help_label.grid(row=1, column=0, sticky="w", padx=(24, 0))
            self.preset_checks[preset.key] = (check, help_label)
            next_row += 1
        self.cap_label = ttk.Label(inner, style="MutedCard.TLabel",
                                   wraplength=270)
        self.cap_label.grid(row=next_row, column=0, sticky="w", pady=(6, 0))
        next_row += 1
        lod_frame = ttk.Frame(inner, style="Card.TFrame")
        lod_frame.grid(row=next_row, column=0, sticky="ew", pady=(2, 0))
        lod_frame.columnconfigure(0, weight=1)
        self.lod_check = ttk.Checkbutton(lod_frame, variable=self.lod_var,
                                         style="Card.TCheckbutton")
        self.lod_check.grid(row=0, column=0, sticky="w")
        self.lod_help = ttk.Label(lod_frame, style="MutedCard.TLabel", wraplength=270)
        self.lod_help.grid(row=1, column=0, sticky="w", padx=(24, 0))

    def _build_preview_card(self, parent, row, column=1):
        ttk = self.ttk
        self.card_preview = self._card(parent)
        self.card_preview.grid(row=row, column=column, sticky="nsew", padx=(4, 0))
        inner = self._card_body(self.card_preview, (8, 10))
        self.label_preview = ttk.Label(inner, style="Section.TLabel")
        self.label_preview.grid(row=0, column=0, sticky="w")
        self.preview_help = ttk.Label(inner, style="MutedCard.TLabel")
        self.preview_help.grid(row=1, column=0, sticky="w", pady=(2, 0))
        ttk.Separator(inner, orient="horizontal").grid(row=2, column=0, sticky="ew",
                                                       pady=(6, 8))
        preview_row = ttk.Frame(inner, style="Card.TFrame")
        preview_row.grid(row=3, column=0, sticky="nsew")
        inner.rowconfigure(3, weight=1)
        preview_row.columnconfigure(0, weight=1)
        preview_row.columnconfigure(1, weight=1)
        preview_row.rowconfigure(0, weight=1)
        preview_row.rowconfigure(1, weight=0)

        self.preview_vanilla_image = self.tk.Label(preview_row, bg=CARD, bd=0,
                                                   highlightthickness=1,
                                                   highlightbackground=BORDER)
        self.preview_vanilla_image.grid(row=0, column=0, sticky="nsew", padx=(3, 3))
        self.preview_vanilla_caption = ttk.Label(preview_row, style="MutedCard.TLabel")
        self.preview_vanilla_caption.grid(row=1, column=0, sticky="n", pady=(2, 0))

        self.preview_preset_image = self.tk.Label(preview_row, bg=CARD, bd=0,
                                                  highlightthickness=1,
                                                  highlightbackground=BORDER)
        self.preview_preset_image.grid(row=0, column=1, sticky="nsew", padx=(3, 3))
        self.preview_preset_caption = ttk.Label(preview_row, style="MutedCard.TLabel")
        self.preview_preset_caption.grid(row=1, column=1, sticky="n", pady=(2, 0))

        self.preview_refs = {}
        self.preview_files = {
            "none": ASSETS_DIR / "preview_none.png",
            "vanilla": ASSETS_DIR / "preview_vanilla.png",
            "subtle": ASSETS_DIR / "preview_subtle.png",
            "balanced": ASSETS_DIR / "preview_balanced.png",
            "extended": ASSETS_DIR / "preview_extended.png",
        }
        if not all(path.is_file() for path in self.preview_files.values()):
            self.card_preview.grid_remove()

    def _build_actions_card(self, parent, row):
        ttk = self.ttk
        card = self._card(parent)
        card.grid(row=row, column=0, sticky="ew", pady=(10, 0))
        inner = self._card_body(card, (16, 14))
        inner.columnconfigure(0, weight=2)
        inner.columnconfigure(1, weight=1)
        self.generate_button = ttk.Button(inner, command=self.generate,
                                          style="Accent.TButton")
        self.generate_button.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self.open_button = ttk.Button(inner, command=self.open_mods,
                                      style="Secondary.TButton")
        self.open_button.grid(row=0, column=1, sticky="ew")
        second = ttk.Frame(inner, style="Card.TFrame")
        second.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        second.columnconfigure(0, weight=0)
        second.columnconfigure(1, weight=1)
        second.columnconfigure(2, weight=0)
        self.log_button = ttk.Button(second, command=self.open_log,
                                     style="Secondary.TButton")
        self.log_button.grid(row=0, column=0, sticky="w")
        self.progress = ttk.Progressbar(second, mode="indeterminate")
        self.progress.grid(row=0, column=1, sticky="ew", padx=(12, 12))
        self.action_note = ttk.Label(second, style="Muted.TLabel")
        self.action_note.grid(row=0, column=2, sticky="e")

    def _build_status_bar(self, parent, row):
        ttk = self.ttk
        bar = ttk.Frame(parent, style="App.TFrame")
        bar.grid(row=row, column=0, sticky="ew", pady=(8, 0))
        bar.columnconfigure(0, weight=1)
        self.status_label = ttk.Label(bar, style="Status.TLabel")
        self.status_label.grid(row=0, column=0, sticky="w")
        support_frame = ttk.Frame(bar, style="App.TFrame")
        support_frame.grid(row=0, column=1, sticky="e", padx=(0, 12))
        self.kofi_icon_label = None
        if self.kofi_icon:
            self.kofi_icon_label = ttk.Label(support_frame, image=self.kofi_icon,
                                             cursor="hand2", style="TLabel")
            self.kofi_icon_label.pack(side="left", padx=(0, 4))
            self.kofi_icon_label.bind("<Button-1>", self._open_support)
        self.support_link = ttk.Label(support_frame, style="Link.TLabel", cursor="hand2")
        self.support_link.pack(side="left")
        self.support_link.bind("<Button-1>", self._open_support)
        self.version_label = ttk.Label(bar, text=f"v{VERSION}", style="Status.TLabel")
        self.version_label.grid(row=0, column=2, sticky="e")

    # -- words ------------------------------------------------------------
    def _vram_text(self):
        if not self.vram_bytes:
            return self.lang.t("vram_unknown")
        return self.lang.t("vram", size=f"{self.vram_bytes / (1024 ** 3):.1f} GB")

    def _retranslate(self):
        lang = self.lang
        self.title_label.config(text=lang.t("title"))
        self.subtitle_label.config(text=lang.t("subtitle", version=VERSION)
                                   + "  -  " + self._vram_text())
        self.label_game.config(text=lang.t("game_folder").upper())
        self.browse_button.config(text=lang.t("browse"))
        self.label_presets.config(text=lang.t("presets").upper())
        self.presets_help.config(text=lang.t("presets_help"))
        for preset in PRESETS:
            check, help_label = self.preset_checks[preset.key]
            check.config(text=lang.t("preset_" + preset.key))
            help_label.config(text=lang.t("preset_" + preset.key + "_help"))
        self.cap_label.config(text=lang.t("cap_help"))
        self.lod_check.config(text=lang.t("lod"))
        self.lod_help.config(text=lang.t("lod_help"))
        self.label_preview.config(text=lang.t("preview").upper())
        self.preview_help.config(text=lang.t("preview_help"))
        self.preview_vanilla_caption.config(text=lang.t("preview_vanilla"))
        self._update_preview()
        self.generate_button.config(text=lang.t("generate"))
        self.open_button.config(text=lang.t("open_mods"))
        self.log_button.config(text=lang.t("view_log"))
        self.support_link.config(text=lang.t("support_kofi"))
        if not self.busy:
            self.set_status(lang.t("idle"), "info")
        self.language_box["values"] = [name for _code, name in LANGUAGES]
        names = {code: name for code, name in LANGUAGES}
        self.lang_var.set(names.get(self.lang.code, "English"))
        self._update_game_status()

    def _set_pill(self, color, text):
        self.pill_dot.itemconfig(self.pill_id, fill=color)
        self.pill_label.config(text=text)

    def _update_game_status(self):
        selected = self.game_var.get().strip()
        self.pill_detail.config(text="")
        if not game_ready(selected):
            self._set_pill(MUTED, self.lang.t("pill_no_folder"))
            return False
        game_dir, _romfs = resolve_game(selected)
        self.pill_detail.config(text=game_dir.name)
        if process_is_running(GAME_EXE, game_dir):
            self._set_pill(DANGER, self.lang.t("pill_running"))
            return True
        self._set_pill(SUCCESS, self.lang.t("pill_closed"))
        return False

    def _preview_ref(self, key):
        base = self.preview_refs.get(key)
        if base is None:
            base = self.tk.PhotoImage(file=str(self.preview_files[key]))
            self.preview_refs[key] = base
        return base

    def _update_preview(self):
        """The original on the left; the strongest selected preset on the right."""
        if not getattr(self, "preview_files", None):
            return
        try:
            refs = {key: self._preview_ref(key) for key in self.preview_files}
        except Exception:
            return

        self.preview_vanilla_image.config(image=refs["vanilla"])
        self.preview_vanilla_caption.config(text=self.lang.t("preview_vanilla"))

        selected = None
        for preset in PRESETS:  # ascending intensity, so the last one wins
            if self.preset_vars[preset.key].get():
                selected = preset

        if selected is None:
            self.preview_preset_image.config(image=refs["none"])
            self.preview_preset_caption.config(text=self.lang.t("preview_none"))
            return

        self.preview_preset_image.config(image=refs[selected.key])
        self.preview_preset_caption.config(text=self.lang.t("preset_" + selected.key))

    # -- actions ----------------------------------------------------------
    def browse(self):
        from tkinter import filedialog
        start = self.game_var.get().strip() or str(DEFAULT_GAME_DIR)
        if not Path(start).is_dir():
            start = str(DEFAULT_GAME_DIR if DEFAULT_GAME_DIR.is_dir() else Path.home())
        chosen = filedialog.askdirectory(title=self.lang.t("game_folder"),
                                         initialdir=start, mustexist=False)
        if chosen:
            self.game_var.set(chosen)
            self._update_game_status()

    def _language_changed(self, _event=None):
        codes = {name: code for code, name in LANGUAGES}
        self.lang = Lang(codes.get(self.lang_var.get(), "en"))
        self._retranslate()

    def log(self, text):
        self.queue.put(str(text))

    def set_status(self, text, kind="info"):
        colors = {"info": MUTED, "ok": SUCCESS, "error": DANGER, "busy": ACCENT}
        self.status_kind = kind
        color = colors.get(kind, MUTED)
        self.status_label.config(text=text, foreground=color)
        hint = {"info": "hint_ready", "ok": "hint_ok",
                "error": "hint_error", "busy": "hint_busy"}.get(kind, "hint_ready")
        self.action_note.config(text=self.lang.t(hint), foreground=color)

    def _append_log_line(self, text):
        self.log_lines.append(text)
        if self.log_text is None:
            return
        try:
            if not self.log_text.winfo_exists():
                self.log_text = None
                return
            self.log_text.config(state="normal")
            self.log_text.insert("end", text + "\n")
            self.log_text.see("end")
            self.log_text.config(state="disabled")
        except Exception:
            self.log_text = None

    def open_log(self):
        if self.log_window is not None and self.log_window.winfo_exists():
            self.log_window.lift()
            return
        tk, ttk = self.tk, self.ttk
        win = tk.Toplevel(self.root)
        win.title(self.lang.t("log"))
        win.geometry("720x340")
        win.transient(self.root)
        win.columnconfigure(0, weight=1)
        win.rowconfigure(0, weight=1)
        frame = ttk.Frame(win, padding=12)
        frame.grid(row=0, column=0, sticky="nsew")
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        text = tk.Text(frame, wrap="word", bg=CARD, fg=TEXT_COLOR, relief="flat",
                       borderwidth=0, font=("Consolas", 9), padx=10, pady=8,
                       highlightthickness=0)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        text.grid(row=0, column=0, sticky="nsew")
        scroll.grid(row=0, column=1, sticky="ns")
        ttk.Button(frame, text=self.lang.t("close"),
                   command=self._close_log).grid(row=1, column=0, columnspan=2,
                                                 sticky="e", pady=(9, 0))
        text.insert("end", "".join(line + "\n" for line in self.log_lines))
        text.see("end")
        text.configure(state="disabled")
        self.log_window = win
        self.log_text = text
        win.protocol("WM_DELETE_WINDOW", self._close_log)

    def _close_log(self):
        if self.log_window is not None:
            try:
                self.log_window.destroy()
            except Exception:
                pass
        self.log_window = None
        self.log_text = None

    def _poll(self):
        while True:
            try:
                text = self.queue.get_nowait()
            except queue.Empty:
                break
            self._append_log_line(text)
        now = time.time()
        if now >= self._pill_check_at:
            self._update_game_status()
            self._pill_check_at = now + 1.0
        if self.busy and self.worker_done and self.queue.empty():
            self.busy = False
            self.worker_done = False
            self.progress.stop()
            if self.worker_error:
                self.set_status(self.lang.t("failed_status"), "error")
            else:
                self.set_status(self.lang.t("idle"), "ok")
            self.generate_button.config(state="normal")
        self._poll_id = self.root.after(120, self._poll)

    def generate(self):
        if self.busy:
            return
        selected = self.game_var.get().strip()
        if not game_ready(selected):
            self.set_status(self.lang.t("no_game"), "error")
            return
        presets = [p for p in PRESETS if self.preset_vars[p.key].get()]
        if not presets:
            self.set_status(self.lang.t("no_preset"), "error")
            return
        game_dir, _romfs = resolve_game(selected)
        if process_is_running(GAME_EXE, game_dir):
            self.set_status(self.lang.t("game_running"), "error")
            self.log(self.lang.t("game_running"))
            return

        lod = self.lod_var.get()
        self.busy = True
        self.worker_done = False
        self.worker_error = None
        self.generate_button.config(state="disabled")
        self.progress.start(12)
        self.set_status(self.lang.t("working"), "busy")
        self.log("--- " + time.strftime("%Y-%m-%d %H:%M:%S") + " ---")

        def work():
            try:
                written = generate(game_dir, presets, lod=lod, lang=self.lang,
                                   log=self.log)
                self.log(self.lang.t("done", count=len(written)))
            except Exception as exc:
                self.worker_error = str(exc)
                self.log(self.lang.t("failed", reason=str(exc)))
            finally:
                self.worker_done = True

        threading.Thread(target=work, daemon=True).start()

    def open_mods(self):
        selected = self.game_var.get().strip()
        game_dir, _romfs = resolve_game(selected) if selected else (DEFAULT_GAME_DIR, "")
        path = mod_root(game_dir)
        try:
            path.mkdir(parents=True, exist_ok=True)
            if os.name == "nt":
                os.startfile(str(path))
            else:
                subprocess.Popen(["xdg-open", str(path)])
        except Exception:
            self.log(self.lang.t("failed", reason=str(path)))

    def _open_support(self, _event=None):
        try:
            import webbrowser
            webbrowser.open(SUPPORT_URL)
        except Exception:
            pass

    def close(self):
        try:
            if getattr(self, "_poll_id", None) is not None:
                self.root.after_cancel(self._poll_id)
        except Exception:
            pass
        self.root.destroy()

    def run(self):
        self.root.mainloop()


# --------------------------------------------------------------------------- #
# a small BYML v7 writer, used by the tests
# --------------------------------------------------------------------------- #
def build_byml(root):
    """Serialise nested dicts, lists, strings, floats, ints and bools."""
    keys = []
    strings = []

    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key not in keys:
                    keys.append(key)
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
        elif isinstance(node, str):
            if node not in strings:
                strings.append(node)

    walk(root)
    key_index = {key: i for i, key in enumerate(keys)}
    string_index = {value: i for i, value in enumerate(strings)}

    key_table = bytearray(b"\xc2" + len(keys).to_bytes(3, "little"))
    key_data = bytearray()
    for key in keys:
        key_table += struct.pack("<I", 4 + len(keys) * 4 + len(key_data))
        key_data += key.encode("utf-8") + b"\0"
    key_table += key_data
    while len(key_table) % 4:
        key_table.append(0)

    string_table = bytearray(b"\xc2" + len(strings).to_bytes(3, "little"))
    string_data = bytearray()
    for value in strings:
        string_table += struct.pack("<I", 4 + len(strings) * 4 + len(string_data))
        string_data += value.encode("utf-8") + b"\0"
    string_table += string_data
    while len(string_table) % 4:
        string_table.append(0)

    key_off = 16
    str_off = key_off + len(key_table)
    nodes_at = str_off + len(string_table)
    body = bytearray()

    def emit_value(value):
        if isinstance(value, (dict, list)):
            node_type = NODE_DICT if isinstance(value, dict) else NODE_ARRAY
            return node_type, nodes_at + emit(value)
        if isinstance(value, bool):
            return NODE_BOOL, 1 if value else 0
        if isinstance(value, int):
            return NODE_S32, value & 0xFFFFFFFF
        if isinstance(value, float):
            return NODE_F32, struct.unpack("<I", struct.pack("<f", value))[0]
        if isinstance(value, str):
            return NODE_STRING, string_index[value]
        if value is None:
            return byml_v7.NODE_NULL, 0
        raise ValueError(f"cannot serialise {value!r}")

    def emit(node):
        if isinstance(node, dict):
            off = len(body)
            body.extend(b"\xc1" + len(node).to_bytes(3, "little"))
            body.extend(b"\0" * (8 * len(node)))
            for index, (key, value) in enumerate(node.items()):
                slot = off + 4 + index * 8
                body[slot:slot + 3] = key_index[key].to_bytes(3, "little")
                value_type, packed = emit_value(value)
                body[slot + 3] = value_type
                struct.pack_into("<I", body, slot + 4, packed)
            return off
        if isinstance(node, list):
            values = [emit_value(value) for value in node]
            off = len(body)
            body.extend(b"\xc0" + len(node).to_bytes(3, "little"))
            body.extend(bytes(value_type for value_type, _packed in values))
            while len(body) % 4:
                body.append(0)
            for _value_type, packed in values:
                body.extend(struct.pack("<I", packed))
            return off
        raise ValueError(f"the root must be a dict or a list, not {type(node).__name__}")

    root_rel = emit(root)
    header = b"YB" + struct.pack("<HIII", 7, key_off, str_off, nodes_at + root_rel)
    return header + bytes(key_table) + bytes(string_table) + bytes(body)


# --------------------------------------------------------------------------- #
# the tests
# --------------------------------------------------------------------------- #
ACTOR_TEST_PATH = "RSDB/ActorInfo.Product.143.rstbl.byml.zs"
LOD_MEMBER = f"{LOD_PARAM_PREFIX}Default.engine__component__LODParam.bgyml"
LOD_OTHER = f"{LOD_PARAM_PREFIX}ForbidPushJobDefault_Default.engine__component__LODParam.bgyml"
LOD_KEEP = "Component/Other/Keep.engine__component__LODParam.bgyml"


def actor_test_rows():
    return [
        {"Category": "MapStatic", "DisplayRadius": 800.0, "LoadRadius": 900.0,
         "CalcRadius": 20.0, "IsFarActor": False},
        {"Category": "MapStatic", "DisplayRadius": 1600.0, "LoadRadius": 1700.0,
         "CalcRadius": 20.0, "IsFarActor": True},
        {"Category": "ObjectGeneral", "DisplayRadius": 100.0, "LoadRadius": 130.0,
         "CalcRadius": 20.0},
        {"Category": "Enemy", "DisplayRadius": 500.0, "LoadRadius": 600.0,
         "CalcRadius": 20.0},
        {"Category": "MapStatic", "DisplayRadius": 300.0, "CalcRadius": 20.0},
        {"Category": "MapStatic", "DisplayRadius": 0.0, "LoadRadius": 100.0},
        {"Category": "MapStatic", "DisplayRadius": 400, "LoadRadius": 500.0},
        {"DisplayRadius": 450.0, "LoadRadius": 550.0},
        {"Category": "MapStatic", "DisplayRadius": 30000.0, "LoadRadius": 30100.0},
        {"Category": "MapStatic", "DisplayRadius": 900.0, "LoadRadius": 950.0},
        {"Category": "MapStatic", "DisplayRadius": 1100.0, "LoadRadius": 1200.0},
        {"Category": "MapStatic", "DisplayRadius": 1000.0, "LoadRadius": 1030.0},
        {"Category": "Cave", "DisplayRadius": 100.0, "LoadRadius": 105.0},
        {"Category": "MapStatic", "DisplayRadius": 2000.0, "LoadRadius": 2100.0},
        {"Category": "MapStatic", "DisplayRadius": 50.0, "LoadRadius": 60.0},
    ]


def make_test_dictionary():
    """A small zstd dictionary, so the test needs nothing from the game."""
    from compression import zstd
    samples = []
    base = b"BGYML v7 synthetic ActorInfo DisplayRadius LoadRadius LODParam "
    for index in range(300):
        samples.append(base + bytes([index % 251]) * 200 + f"block{index}".encode())
    return zstd.train_dict(samples, dict_size=16384)


def build_test_romfs(game_dir):
    """A whole RomFS (image, index and the packs) inside a temporary folder."""
    from compression import zstd
    romfs_dir = Path(game_dir) / "romfs"
    romfs_dir.mkdir(parents=True, exist_ok=True)

    dictionary = make_test_dictionary()
    dic_content = dictionary.dict_content

    actor_table = build_byml(actor_test_rows())
    lod_table = build_byml({
        "AreaNearDistance": 10.0,
        "AreaMiddle0DistanceScale": LOD_VANILLA_SCALE,
        "ActorRadiusScale": 1.0,
        "ActorHeightScale": 1.0,
    })
    lod_other = build_byml({
        "AreaNearDistance": 10.0,
        "ActorRadiusScale": 1.0,
    })
    keep = b"this member must never change"

    resident = sarc.build_sarc([
        (LOD_MEMBER, lod_table),
        (LOD_OTHER, lod_other),
        (LOD_KEEP, keep),
    ])
    dic_sarc = sarc.build_sarc([("pack.zsdic", dic_content),
                                ("zs.zsdic", dic_content)])

    files = [
        (sarc.ZSDIC_PATH, zstd.compress(dic_sarc, level=19)),
        (ACTOR_TEST_PATH, zstd.compress(actor_table, level=19, zstd_dict=dictionary)),
        (RESIDENT_PACK, zstd.compress(resident, level=19, zstd_dict=dictionary)),
    ]

    image = bytearray()
    index = {"status": "pass", "files": []}
    for path, payload in files:
        index["files"].append({"path": path, "offset": len(image), "size": len(payload)})
        image += payload

    (romfs_dir / "romfs.bin").write_bytes(bytes(image))
    (romfs_dir / "index.json").write_bytes(json.dumps(index, indent=1).encode("utf-8"))
    return dictionary


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def read_actor(mod_dir, dictionary):
    from compression import zstd
    path = Path(mod_dir).joinpath("romfs", *ACTOR_TEST_PATH.split("/"))
    raw = zstd.decompress(path.read_bytes(), zstd_dict=dictionary)
    table = byml_v7.BymlV7(raw)
    return raw, list(iter_actor_rows(table))


def read_lod_value(payload):
    """The AreaMiddle0DistanceScale of a LOD profile, or None."""
    table = byml_v7.BymlV7(payload)
    for key, value_type, _value, value_off in table.entries(table.root_off):
        if key == LOD_FIELD and value_type == NODE_S32:
            return struct.unpack_from("<i", table.data, value_off)[0]
    return None


def selftest():
    """The tests: a whole game in a temporary folder, written and checked."""
    from compression import zstd
    print(f"{APP_NAME} {VERSION} - self test")
    with tempfile.TemporaryDirectory(prefix="drawdistance-selftest-") as tmp:
        game_dir = Path(tmp) / "Zelda TotK"
        game_dir.mkdir(parents=True, exist_ok=True)
        dictionary = build_test_romfs(game_dir)

        romfs = sarc.Romfs(str(game_dir / "romfs"))
        try:
            original_actor = romfs.read(ACTOR_TEST_PATH)
            original_resident = romfs.read(RESIDENT_PACK)
            check(find_actor_tables(romfs) == [ACTOR_TEST_PATH],
                  "the ActorInfo table was not found")
        finally:
            romfs.close()

        actor_raw = zstd.decompress(original_actor, zstd_dict=dictionary)
        resident_archive = sarc.SarcArchive(
            zstd.decompress(original_resident, zstd_dict=dictionary))

        first_rows = None
        for preset in PRESETS:
            print(f"  preset {preset.folder}")
            written = generate(game_dir, [preset], lod=True, lang=Lang("en"),
                               log=lambda text: print("    " + text))
            check(len(written) == 1, f"the preset wrote {len(written)} mods")
            mod_dir = mod_root(game_dir) / preset.folder
            check(read_marker(mod_dir) is not None, "the marker file is missing")
            manifest = mod_dir / MANIFEST_NAME
            check(manifest.is_file(), "the manifest is missing")

            rows = {}
            for line in manifest.read_bytes().decode("utf-8").splitlines():
                if line.startswith("#"):
                    continue
                rel, size, sha, original = line.split("\t")
                rows[rel] = (int(size), sha, original)
            check(len(rows) == 2, f"the manifest lists {len(rows)} files")
            for rel, (size, sha, original) in rows.items():
                target = mod_dir.joinpath(*rel.split("/"))
                check(target.is_file(), f"{rel} is missing")
                check(target.stat().st_size == size, f"{rel} has another size")
                check(sha256_file(target) == sha, f"{rel} has another hash")
            check(rows[f"romfs/{ACTOR_TEST_PATH}"][2] == sarc.sha256(original_actor),
                  "the manifest's original hash of the actor table is wrong")
            check(rows[f"romfs/{RESIDENT_PACK}"][2] == sarc.sha256(original_resident),
                  "the manifest's original hash of ResidentCommon is wrong")

            raw, patched_rows = read_actor(mod_dir, dictionary)
            if first_rows is None:
                first_rows = patched_rows
            factor = preset.factor
            by_category = {}
            for row in patched_rows:
                by_category.setdefault(row.get("Category"), []).append(row)

            before_rows = list(iter_actor_rows(byml_v7.BymlV7(actor_raw)))
            pairs = list(zip(before_rows, patched_rows))

            def patched_row(display, category="MapStatic"):
                for old, new in pairs:
                    if (old.get("Category") == category
                            and old.get("DisplayRadius") == display):
                        return new
                raise AssertionError(f"the row {category} {display} disappeared")

            def expected_display(value):
                return max(value, min(value * factor, MAX_DISPLAY_RADIUS))

            def expected_load(old_load, display):
                return max(old_load, min(max(old_load, display + LOAD_MARGIN),
                                         MAX_LOAD_RADIUS))

            near = patched_row(800.0)
            check(abs(near["DisplayRadius"] - expected_display(800.0)) < 1e-3,
                  f"the static display radius is {near['DisplayRadius']}")
            check(abs(near["LoadRadius"] - expected_load(900.0, near["DisplayRadius"])) < 1e-3,
                  f"the static load radius is {near['LoadRadius']}")
            check(near["DisplayRadius"] <= MAX_DISPLAY_RADIUS,
                  "a short radius went past the 1 km ceiling")

            far = patched_row(1600.0)
            check(far["DisplayRadius"] == 1600.0 and far["LoadRadius"] == 1700.0,
                  "the long vanilla radius was changed")
            keep = patched_row(2000.0)
            check(keep["DisplayRadius"] == 2000.0 and keep["LoadRadius"] == 2100.0,
                  "a radius above the ceiling was reduced")

            ceiling = patched_row(900.0)
            check(ceiling["DisplayRadius"] == MAX_DISPLAY_RADIUS,
                  f"the 900 m row stopped at {ceiling['DisplayRadius']}")
            check(ceiling["LoadRadius"] == MAX_LOAD_RADIUS - 30.0,
                  f"the 900 m load radius is {ceiling['LoadRadius']}")
            at_cap = patched_row(1000.0)
            check(at_cap["DisplayRadius"] == 1000.0 and at_cap["LoadRadius"] == 1030.0,
                  "the row exactly at the ceiling moved")
            above = patched_row(1100.0)
            check(above["DisplayRadius"] == 1100.0 and above["LoadRadius"] == 1200.0,
                  "the row above the ceiling moved")

            small = patched_row(50.0)
            check(abs(small["DisplayRadius"] - 50.0 * factor) < 1e-3,
                  f"the small radius is {small['DisplayRadius']}")
            check(abs(small["LoadRadius"] - (small["DisplayRadius"] + LOAD_MARGIN)) < 1e-3,
                  f"the small load radius is {small['LoadRadius']}")

            for old, new in pairs:
                old_display = old.get("DisplayRadius")
                old_load = old.get("LoadRadius")
                if old_display is None or old_load is None:
                    check(new.get("DisplayRadius") == old_display
                          and new.get("LoadRadius") == old_load,
                          "a row without both radii was touched")
                    continue
                if (new["DisplayRadius"] == old_display
                        and new["LoadRadius"] == old_load):
                    continue
                check(new["DisplayRadius"] >= old_display,
                      "a display radius was reduced")
                check(new["LoadRadius"] >= old_load,
                      "a load radius was reduced")
                check(new["DisplayRadius"] <= max(old_display, MAX_DISPLAY_RADIUS),
                      "a display radius went past the ceiling")
                if new["LoadRadius"] <= MAX_LOAD_RADIUS:
                    check(new["LoadRadius"] >= new["DisplayRadius"] + LOAD_MARGIN - 1e-3,
                          "LoadRadius fell inside the minimum margin")

            enemy = by_category["Enemy"][0]
            check(enemy["DisplayRadius"] == 500.0 and enemy["LoadRadius"] == 600.0,
                  "the enemy row was touched")
            general = patched_row(100.0, "ObjectGeneral")
            check(abs(general["DisplayRadius"] - 100.0 * factor) < 1e-3,
                  "the object row was not scaled")
            cave = patched_row(100.0, "Cave")
            check(abs(cave["DisplayRadius"] - 100.0 * factor) < 1e-3,
                  "the cave row was not scaled")
            unreachable = [row for row in by_category[None]]
            check(unreachable[0]["DisplayRadius"] == 450.0,
                  "the row without a category was touched")
            check(patched_row(30000.0)["DisplayRadius"] == 30000.0,
                  "the row above the ceiling was touched")

            # only the four bytes of each radius may differ, and no row may move
            diffs = diff_positions(actor_raw, raw)
            allowed = set()
            for row in patched_rows:
                if row.get("Category") in STATIC_CATEGORIES:
                    for key in ("_display_off", "_load_off"):
                        if key in row:
                            allowed.update(range(row[key], row[key] + 4))
            check(all(pos in allowed for pos in diffs),
                  f"{sum(pos not in allowed for pos in diffs)} bytes changed outside the radii")
            check(len(rows) == 2, "the mod wrote an unexpected number of files")

            # the LOD pack: one field moved, the other member is untouched
            packed = mod_dir.joinpath(*f"romfs/{RESIDENT_PACK}".split("/")).read_bytes()
            archive = sarc.SarcArchive(zstd.decompress(packed, zstd_dict=dictionary))
            check(archive.names() == resident_archive.names(),
                  "ResidentCommon lost a member")
            check(read_lod_value(archive.member(LOD_MEMBER)) == preset.lod_scale,
                  "the LOD scale is not the preset's")
            check(archive.member(LOD_KEEP) == resident_archive.member(LOD_KEEP),
                  "a member outside the LOD folder changed")
            check(archive.member(LOD_OTHER) == resident_archive.member(LOD_OTHER),
                  "a LOD profile without the field changed")

        # a second run without the LOD pack removes the stale file
        balanced = PRESET_BY_KEY["balanced"]
        mod_dir = mod_root(game_dir) / balanced.folder
        generate(game_dir, [balanced], lod=False, lang=Lang("en"), log=lambda text: None)
        check(not mod_dir.joinpath(*f"romfs/{RESIDENT_PACK}".split("/")).exists(),
              "the LOD file stayed after it was turned off")
        marker = read_marker(mod_dir)
        check(marker is not None and marker["files"] == [f"romfs/{ACTOR_TEST_PATH}"],
              "the marker kept the removed file")
        check(any((mod_dir / "backup").rglob("ResidentCommon.pack.zs")),
              "the removed file was not backed up")

        # the folders of the first release are moved out of mods
        legacy = mod_root(game_dir) / "Draw Distance - Ultra (2.0x)"
        legacy.mkdir(parents=True)
        (legacy / STATE_NAME).write_bytes(
            json.dumps({"tool": APP_NAME, "preset": "ultra"}).encode("utf-8"))
        (legacy / "old.txt").write_bytes(b"old")
        foreign_legacy = mod_root(game_dir) / "Draw Distance - Subtle (1.35x)"
        foreign_legacy.mkdir(parents=True)
        (foreign_legacy / "keep.txt").write_bytes(b"not ours")
        generate(game_dir, [balanced], lod=False, lang=Lang("en"), log=lambda text: None)
        check(not legacy.exists(), "the old preset folder stayed in mods")
        moved = list((game_dir / "mods_backup_draw_distance").rglob(
            "Draw Distance - Ultra (2.0x)"))
        check(len(moved) == 1 and (moved[0] / "old.txt").is_file(),
              "the old preset folder was not moved with its contents")
        check(foreign_legacy.is_dir(),
              "a folder of another tool was moved out of mods")

        # a folder this tool did not make is refused
        foreign = mod_root(game_dir) / "Somebody Else"
        foreign.mkdir(parents=True)
        try:
            check_mod_folder(foreign, Lang("en"))
        except IOError:
            pass
        else:
            raise AssertionError("a foreign folder was accepted")

        # the recommendation is the same for every GPU
        for size in (4, 8, 12, 24):
            check(suggest_preset_key(size * 1024 ** 3) == "balanced",
                  f"the {size} GB recommendation is wrong")
        check(suggest_preset_key(None) == "balanced",
              "the recommendation without a GPU is wrong")

        print("  presets:", ", ".join(
            f"{p.key}={p.factor}x, LOD {p.lod_scale} ({p.lod_meters:.0f} m)" for p in PRESETS))

    print("self test: everything passed")
    return 0


def smoke():
    """Open the window and close it again."""
    print(f"{APP_NAME} {VERSION} - smoke test")
    enable_dpi()
    app = DrawDistanceApp(lang_code=detect_language())
    app.root.after(400, app.close)
    app.run()
    print("smoke test: the window opened and closed")
    return 0


# --------------------------------------------------------------------------- #
def main(argv=None):
    parser = argparse.ArgumentParser(description=f"{APP_NAME} {VERSION}")
    parser.add_argument("--selftest", action="store_true",
                        help="run the tests in a temporary folder")
    parser.add_argument("--smoke", action="store_true",
                        help="open the window and close it again")
    parser.add_argument("--generate", action="store_true",
                        help="write the mods without a window")
    parser.add_argument("--game", default=str(DEFAULT_GAME_DIR),
                        help="the folder with the game's romfs")
    parser.add_argument("--presets", default="balanced",
                        help="the presets to write (subtle, balanced, extended)")
    parser.add_argument("--no-lod", action="store_true",
                        help="leave the LOD profiles alone")
    parser.add_argument("--lang", default="", choices=["", "en", "pt", "es"],
                        help="the language of the window")
    args = parser.parse_args(argv)

    if args.selftest:
        return selftest()
    if args.smoke:
        return smoke()
    enable_dpi()
    if args.generate:
        lang = Lang(args.lang or detect_language())
        keys = [key.strip() for key in args.presets.split(",") if key.strip()]
        presets = [PRESET_BY_KEY[key] for key in keys if key in PRESET_BY_KEY]
        if not presets:
            print("no known preset")
            return 2
        game_dir, _romfs = resolve_game(args.game)
        if process_is_running(GAME_EXE, game_dir):
            print(lang.t("game_running"))
            return 3
        written = generate(game_dir, presets, lod=not args.no_lod, lang=lang,
                           log=lambda text: print(text))
        print(lang.t("done", count=len(written)))
        return 0

    app = DrawDistanceApp(lang_code=args.lang or detect_language())
    app.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
