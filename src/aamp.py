"""
AAMP v2 reader/writer for the TotK Clarity Patcher.

AAMP ("binary resource parameter archives") is the format Nintendo's agl
library uses for the environment, lighting, bloom, depth of field and colour
correction files inside ``Env/GameScene.Nin_NX_NVN.genvb.zs``.  It is *not*
BYML: the names are stored as CRC32 hashes and the tree is a compact table of
parameter lists, parameter objects and parameters.

What this module knows
----------------------
  * the 0x30 byte header, the parameter IO (always named ``param_root``), the
    12 byte parameter lists, the 8 byte parameter objects and the 8 byte
    parameters;
  * the value types the game uses here: f32, color (RGBA), bool, int, u32,
    vec2/3/4, quat, the fixed size curves, and the string types;
  * how to find a parameter by its human path (``Fog/Fog0/Color``) by hashing
    every segment with CRC32 and comparing it to the stored hashes;
  * how to overwrite a single 32-bit component in place, and how to "unshare"
    a value first when the game's own writer deduplicated it with another
    parameter (see below).

Why a dedicated module
----------------------
``byml_v7.py`` cannot read these files (they are AAMP, not BYML), and the
bundled ``oead`` is a 3 MB binary that the shipped tool deliberately does not
depend on.  This module keeps the tool dependency free and, like
``byml_v7.py``, never re-serialises the document: it writes the exact 4 bytes
of the target value and proves with ``snapshot()`` that nothing else moved.

The shared data caveat
----------------------
The game's AAMP writer deduplicates identical values inside the data section:
several parameters can point at the same 4 (or 16) bytes.  Writing such a
value in place would silently change every parameter that shares it.  When
``allow_clone`` is set, a shared value is copied to a fresh slot at the end of
the data section and only the target parameter is repointed, so the other
parameters keep their original value.  This grows the member by the size of
the value; the caller repacks the SARC around it.  Without ``allow_clone`` a
shared value is skipped instead of being written blindly.
"""

import struct
import zlib

MAGIC = b"AAMP"
HEADER_SIZE = 0x30
MAX_DEPTH = 64

# value type ids (agl::utl::Parameter)
TYPE_BOOL = 0
TYPE_F32 = 1
TYPE_INT = 2
TYPE_VEC2 = 3
TYPE_VEC3 = 4
TYPE_VEC4 = 5
TYPE_COLOR = 6
TYPE_STRING32 = 7
TYPE_STRING64 = 8
TYPE_CURVE1 = 9
TYPE_CURVE2 = 10
TYPE_CURVE3 = 11
TYPE_CURVE4 = 12
TYPE_BUFFER_INT = 13
TYPE_BUFFER_F32 = 14
TYPE_STRING256 = 15
TYPE_QUAT = 16
TYPE_U32 = 17
TYPE_BUFFER_U32 = 18
TYPE_BUFFER_BINARY = 19
TYPE_STRING_REF = 20

TYPE_NAMES = {
    TYPE_BOOL: "bool", TYPE_F32: "f32", TYPE_INT: "int", TYPE_VEC2: "vec2",
    TYPE_VEC3: "vec3", TYPE_VEC4: "vec4", TYPE_COLOR: "color",
    TYPE_STRING32: "string32", TYPE_STRING64: "string64",
    TYPE_CURVE1: "curve1", TYPE_CURVE2: "curve2", TYPE_CURVE3: "curve3",
    TYPE_CURVE4: "curve4", TYPE_BUFFER_INT: "buffer_int",
    TYPE_BUFFER_F32: "buffer_f32", TYPE_STRING256: "string256",
    TYPE_QUAT: "quat", TYPE_U32: "u32", TYPE_BUFFER_U32: "buffer_u32",
    TYPE_BUFFER_BINARY: "buffer_binary", TYPE_STRING_REF: "string_ref",
}

# fixed size of each value type, in bytes; variable types are not listed
TYPE_SIZES = {
    TYPE_BOOL: 1, TYPE_F32: 4, TYPE_INT: 4, TYPE_VEC2: 8, TYPE_VEC3: 12,
    TYPE_VEC4: 16, TYPE_COLOR: 16, TYPE_CURVE1: 128, TYPE_CURVE2: 256,
    TYPE_CURVE3: 384, TYPE_CURVE4: 512, TYPE_QUAT: 16, TYPE_U32: 4,
}

STRING_TYPES = (TYPE_STRING32, TYPE_STRING64, TYPE_STRING256, TYPE_STRING_REF)
BUFFER_TYPES = (TYPE_BUFFER_INT, TYPE_BUFFER_F32, TYPE_BUFFER_U32,
                TYPE_BUFFER_BINARY)


class AampError(Exception):
    """The file is not the AAMP the game uses, or a value cannot be written."""


class AampMissing(AampError):
    """A list, object or parameter of the requested path is not in the file."""


class AampExpected(AampError):
    """The value on disk is not the original this patch was written for."""


class AampShared(AampError):
    """The value is shared with another parameter and may not be written as is."""


def name_hash(name):
    """The CRC32 the game stores for a list, object or parameter name."""
    return zlib.crc32(name.encode("utf-8")) & 0xFFFFFFFF


def align_up(value, alignment):
    return (value + alignment - 1) // alignment * alignment


def _same_bits(value, expected, endian="<"):
    """True when `value` and `expected` are the same 32-bit float."""
    return (struct.pack(endian + "f", float(value))
            == struct.pack(endian + "f", float(expected)))


class _Param(object):
    __slots__ = ("name", "type", "data_info", "offset", "data_offset", "coord")

    def __init__(self, name, param_offset, data_info):
        self.name = name
        self.type = (data_info >> 24) & 0xFF
        self.data_info = data_info
        self.offset = param_offset
        self.data_offset = param_offset + (data_info & 0xFFFFFF) * 4
        self.coord = ""


class _Object(object):
    __slots__ = ("name", "offset", "params", "coord")

    def __init__(self, name, offset):
        self.name = name
        self.offset = offset
        self.params = []
        self.coord = ""


class _List(object):
    __slots__ = ("name", "offset", "lists", "objects", "coord")

    def __init__(self, name, offset):
        self.name = name
        self.offset = offset
        self.lists = []
        self.objects = []
        self.coord = ""


class Aamp(object):
    """A read/write view over an AAMP v2 buffer.

    The buffer may be ``bytes`` (read only) or ``bytearray`` (writable); the
    write helpers refuse a read-only buffer instead of failing obscurely.  The
    document is never re-serialised: only the 4 bytes of a value are touched.
    """

    def __init__(self, data):
        self.data = data
        if len(data) < HEADER_SIZE or data[:4] != MAGIC:
            raise AampError("not an AAMP file (magic %r)" % data[:4])
        # the version tells us the endianness before the flags can be read
        le_version = struct.unpack_from("<I", data, 4)[0]
        be_version = struct.unpack_from(">I", data, 4)[0]
        if le_version == 2:
            self.endian = "<"
        elif be_version == 2:
            self.endian = ">"
        else:
            raise AampError("AAMP version %d is not supported"
                            % (le_version if le_version else be_version))
        self.version = 2
        self.flags = self.u32(0x08)
        self.file_size = self.u32(0x0C)
        self.param_io_version = self.u32(0x10)
        self.io_offset = self.u32(0x14)
        self.num_lists = self.u32(0x18)
        self.num_objects = self.u32(0x1C)
        self.num_params = self.u32(0x20)
        self.data_size = self.u32(0x24)
        self.string_size = self.u32(0x28)
        self.unknown_count = self.u32(0x2C)
        if self.file_size not in (0, len(data)):
            raise AampError("the file says it is %d bytes but holds %d"
                            % (self.file_size, len(data)))
        type_end = HEADER_SIZE + self.io_offset
        if self.io_offset < 4 or type_end > len(data):
            raise AampError("the parameter IO offset is outside the file")
        raw_type = bytes(data[HEADER_SIZE:type_end])
        self.type = raw_type.split(b"\0", 1)[0].decode("ascii", "replace")
        self._seen_lists = set()
        self._lists = []
        self._objects = []
        self._params = []
        self.io = self._parse_list(type_end, 0)
        self._assign(self.io, "R")
        if self.io.name != name_hash("param_root"):
            raise AampError("the parameter IO is not param_root")

    # -- primitives -------------------------------------------------------
    def u32(self, offset):
        return struct.unpack_from(self.endian + "I", self.data, offset)[0]

    def set_u32(self, offset, value):
        if not isinstance(self.data, bytearray):
            raise AampError("this buffer is read-only; work on a bytearray")
        struct.pack_into(self.endian + "I", self.data, offset, value)

    # -- parsing ----------------------------------------------------------
    def _parse_list(self, offset, depth):
        if depth > MAX_DEPTH:
            raise AampError("the parameter tree is deeper than %d levels"
                            % MAX_DEPTH)
        if offset in self._seen_lists:
            raise AampError("the parameter tree loops at 0x%X" % offset)
        if offset + 12 > len(self.data):
            raise AampError("a parameter list at 0x%X is truncated" % offset)
        self._seen_lists.add(offset)
        node = _List(self.u32(offset), offset)
        lists_info = self.u32(offset + 4)
        objects_info = self.u32(offset + 8)
        lists_at = offset + (lists_info & 0xFFFF) * 4
        lists_count = lists_info >> 16
        objects_at = offset + (objects_info & 0xFFFF) * 4
        objects_count = objects_info >> 16
        for i in range(lists_count):
            node.lists.append(self._parse_list(lists_at + i * 12, depth + 1))
        for i in range(objects_count):
            node.objects.append(self._parse_object(objects_at + i * 8))
        self._lists.append(node)
        return node

    def _parse_object(self, offset):
        if offset + 8 > len(self.data):
            raise AampError("a parameter object at 0x%X is truncated" % offset)
        node = _Object(self.u32(offset), offset)
        params_info = self.u32(offset + 4)
        params_at = offset + (params_info & 0xFFFF) * 4
        params_count = params_info >> 16
        for i in range(params_count):
            node.params.append(self._parse_param(params_at + i * 8))
        self._objects.append(node)
        return node

    def _parse_param(self, offset):
        if offset + 8 > len(self.data):
            raise AampError("a parameter at 0x%X is truncated" % offset)
        node = _Param(self.u32(offset), offset, self.u32(offset + 4))
        self._params.append(node)
        return node

    def _assign(self, node, coord):
        node.coord = coord
        if isinstance(node, _List):
            for i, child in enumerate(node.lists):
                self._assign(child, "%s/L%d" % (coord, i))
            for j, obj in enumerate(node.objects):
                self._assign(obj, "%s/O%d" % (coord, j))
        elif isinstance(node, _Object):
            for k, param in enumerate(node.params):
                self._assign(param, "%s/P%d" % (coord, k))

    # -- lookup -----------------------------------------------------------
    @staticmethod
    def _find_list(node, name):
        wanted = name_hash(name)
        for child in node.lists:
            if child.name == wanted:
                return child
        return None

    @staticmethod
    def _find_object(node, name):
        wanted = name_hash(name)
        for child in node.objects:
            if child.name == wanted:
                return child
        return None

    @staticmethod
    def _find_param(node, name):
        wanted = name_hash(name)
        for child in node.params:
            if child.name == wanted:
                return child
        return None

    def resolve(self, path):
        """The parameter at a human path such as ``Fog/Fog0/Color``."""
        parts = [part for part in path.split("/") if part]
        if not parts:
            raise AampMissing("an empty parameter path")
        node = self.io
        for index, part in enumerate(parts):
            last = index == len(parts) - 1
            if isinstance(node, _List):
                child = self._find_list(node, part)
                if child is not None:
                    node = child
                    continue
                obj = self._find_object(node, part)
                if obj is not None:
                    if last:
                        raise AampError("%s ends at an object, not a value"
                                        % path)
                    node = obj
                    continue
                raise AampMissing("no list or object %r in %s" % (part, path))
            if isinstance(node, _Object):
                if not last:
                    raise AampMissing("%r has no nested lists" % part)
                param = self._find_param(node, part)
                if param is None:
                    raise AampMissing("no parameter %r in this object" % part)
                return param
            raise AampMissing("%r is not a list or object" % part)
        raise AampMissing("no parameter at %s" % path)

    def has(self, path):
        try:
            self.resolve(path)
            return True
        except AampMissing:
            return False

    # -- values -----------------------------------------------------------
    def value_bytes(self, param):
        """The raw bytes of a parameter value (for the snapshot)."""
        size = TYPE_SIZES.get(param.type)
        if size is not None:
            end = param.data_offset + size
            if param.data_offset < 0 or end > len(self.data):
                raise AampError("the value of %r is outside the file" % param.coord)
            return bytes(self.data[param.data_offset:end])
        if param.type in STRING_TYPES:
            start = param.data_offset
            if start < 0 or start >= len(self.data):
                raise AampError("the string of %r is outside the file" % param.coord)
            end = self.data.find(b"\0", start, min(len(self.data), start + 1024))
            if end < 0:
                raise AampError("the string of %r is not terminated" % param.coord)
            return bytes(self.data[start:end + 1])
        # buffers carry their length in the data section; the descriptor is
        # enough for the snapshot, which only has to notice a change
        return struct.pack(self.endian + "I", param.data_info)

    def f32(self, path):
        param = self.resolve(path)
        if param.type != TYPE_F32:
            raise AampError("%s is %s, expected f32"
                            % (path, TYPE_NAMES.get(param.type, hex(param.type))))
        return struct.unpack_from(self.endian + "f", self.data,
                                  param.data_offset)[0]

    def color(self, path):
        param = self.resolve(path)
        if param.type != TYPE_COLOR:
            raise AampError("%s is %s, expected color"
                            % (path, TYPE_NAMES.get(param.type, hex(param.type))))
        return struct.unpack_from(self.endian + "4f", self.data,
                                  param.data_offset)

    def _component_offset(self, param, component):
        if param.type == TYPE_F32:
            if component != 0:
                raise AampError("an f32 has only one component")
            return param.data_offset
        if param.type == TYPE_COLOR:
            if component not in (0, 1, 2, 3):
                raise AampError("a color has components 0 to 3")
            return param.data_offset + component * 4
        raise AampError("%s is %s, not a float or color"
                        % (param.coord, TYPE_NAMES.get(param.type, hex(param.type))))

    def _component_value(self, param, component):
        offset = self._component_offset(param, component)
        return struct.unpack_from(self.endian + "f", self.data, offset)[0]

    def _is_shared(self, param, component):
        """True when another parameter covers the same 4 bytes."""
        start = self._component_offset(param, component)
        end = start + 4
        for other in self._params:
            if other is param:
                continue
            size = TYPE_SIZES.get(other.type)
            if size is None:
                continue
            other_start = other.data_offset
            other_end = other_start + size
            if other_start < end and other_end > start:
                return True
        return False

    # -- writing ----------------------------------------------------------
    def _require_writable(self):
        if not isinstance(self.data, bytearray):
            raise AampError("this buffer is read-only; work on a bytearray")

    def _clone_value(self, param):
        """Copy `param`'s whole value to a fresh slot and repoint it."""
        self._require_writable()
        size = TYPE_SIZES.get(param.type)
        if size is None:
            raise AampShared("cannot unshare a %s value"
                             % TYPE_NAMES.get(param.type, hex(param.type)))
        if self.string_size or self.unknown_count:
            raise AampShared("the data section is not the last section")
        params_end = max(p.offset + 8 for p in self._params)
        if params_end + self.data_size != len(self.data):
            raise AampShared("the data section does not end the file")
        if self.u32(0x0C) != len(self.data):
            raise AampShared("the file size field is not the real size")
        value = self.value_bytes(param)
        new_offset = len(self.data)
        self.data += value
        padding = (-len(self.data)) % 4
        if padding:
            self.data += b"\0" * padding
        self.set_u32(0x0C, len(self.data))
        self.set_u32(0x24, self.data_size + len(value) + padding)
        delta = new_offset - param.offset
        if delta < 0 or delta % 4:
            raise AampShared("the new slot is not addressable")
        words = delta // 4
        if words > 0xFFFFFF:
            raise AampShared("the new slot is too far away")
        self.set_u32(param.offset + 4,
                     (param.data_info & 0xFF000000) | words)
        return new_offset, size, padding

    def snapshot(self):
        """Flatten the document to (coord, kind, name, type, value) tuples.

        Lists and objects keep their shape (the number of children); every
        parameter keeps its name hash, type and raw value bytes.  Comparing
        two snapshots proves that a patch changed exactly the values it meant
        to and nothing else, whatever the layout of the file is.
        """
        out = []

        def walk_list(node, coord):
            out.append((coord, "L", node.name,
                        (len(node.lists), len(node.objects)), None))
            for i, child in enumerate(node.lists):
                walk_list(child, "%s/L%d" % (coord, i))
            for j, obj in enumerate(node.objects):
                walk_object(obj, "%s/O%d" % (coord, j))

        def walk_object(node, coord):
            out.append((coord, "O", node.name, len(node.params), None))
            for k, param in enumerate(node.params):
                out.append(("%s/P%d" % (coord, k), "P", param.name,
                            param.type, self.value_bytes(param)))

        walk_list(self.io, "R")
        return out


class _ListSpec(object):
    """A parameter list for build_aamp (tests and future rebuilds)."""

    def __init__(self, name, lists=None, objects=None):
        self.name = name
        self.lists = list(lists or [])
        self.objects = list(objects or [])


class _ObjectSpec(object):
    """A parameter object for build_aamp."""

    def __init__(self, name, params=None):
        self.name = name
        # params: [(name, type, value)]
        self.params = list(params or [])


def list_spec(name, lists=None, objects=None):
    return _ListSpec(name, lists, objects)


def object_spec(name, params=None):
    return _ObjectSpec(name, params)


def _pack_value(endian, value_type, value):
    """The raw bytes of a value for build_aamp."""
    if value_type == TYPE_BOOL:
        return struct.pack("B", 1 if value else 0)
    if value_type == TYPE_F32:
        return struct.pack(endian + "f", float(value))
    if value_type == TYPE_INT:
        return struct.pack(endian + "i", int(value))
    if value_type == TYPE_U32:
        return struct.pack(endian + "I", int(value))
    if value_type == TYPE_VEC2:
        return struct.pack(endian + "2f", *[float(v) for v in value])
    if value_type == TYPE_VEC3:
        return struct.pack(endian + "3f", *[float(v) for v in value])
    if value_type == TYPE_VEC4 or value_type == TYPE_QUAT:
        return struct.pack(endian + "4f", *[float(v) for v in value])
    if value_type == TYPE_COLOR:
        return struct.pack(endian + "4f", *[float(v) for v in value])
    raise AampError("build_aamp cannot build a %s value"
                    % TYPE_NAMES.get(value_type, hex(value_type)))


def build_aamp(type_name, root, endian="<"):
    """A valid AAMP archive for the self test.

    The layout follows the game's: header, type string, parameter lists,
    objects, parameters, data section.  Identical values are deduplicated into
    one slot exactly like the game's own writer does, so the tests exercise
    the shared-value path.
    """
    if endian not in ("<", ">"):
        raise AampError("unknown byte order %r" % endian)
    type_bytes = type_name.encode("ascii") + b"\0"
    type_pad = align_up(len(type_bytes), 4)
    type_block = type_bytes + b"\0" * (type_pad - len(type_bytes))

    list_order = []
    queue = [root]
    while queue:
        node = queue.pop(0)
        list_order.append(node)
        queue.extend(node.lists)

    object_order = []
    for node in list_order:
        object_order.extend(node.objects)

    param_order = []
    for obj in object_order:
        param_order.extend(obj.params)

    lists_at = HEADER_SIZE + type_pad
    objects_at = lists_at + len(list_order) * 12
    params_at = objects_at + len(object_order) * 8
    data_at = params_at + len(param_order) * 8

    # the data pool, with exact duplicate blobs shared
    pool = bytearray()
    cache = {}
    for name, value_type, value in param_order:
        blob = _pack_value(endian, value_type, value)
        key = blob
        if key in cache:
            offset = cache[key]
        else:
            pad = (-len(pool)) % 4
            pool += b"\0" * pad
            offset = len(pool)
            pool += blob
            pool += b"\0" * ((-len(pool)) % 4)
            cache[key] = offset

    list_index = dict((id(node), i) for i, node in enumerate(list_order))
    object_index = dict((id(node), i) for i, node in enumerate(object_order))
    param_index = dict((id(node), i) for i, node in enumerate(param_order))
    param_value_offset = {}
    for index, param in enumerate(param_order):
        name, value_type, value = param
        param_value_offset[index] = cache[_pack_value(endian, value_type, value)]

    out = bytearray(data_at + len(pool))
    out[0:4] = MAGIC
    struct.pack_into(endian + "I", out, 0x04, 2)
    struct.pack_into(endian + "I", out, 0x08, 0x03)
    struct.pack_into(endian + "I", out, 0x0C, len(out))
    struct.pack_into(endian + "I", out, 0x10, 0)
    struct.pack_into(endian + "I", out, 0x14, type_pad)
    struct.pack_into(endian + "I", out, 0x18, len(list_order))
    struct.pack_into(endian + "I", out, 0x1C, len(object_order))
    struct.pack_into(endian + "I", out, 0x20, len(param_order))
    struct.pack_into(endian + "I", out, 0x24, len(pool))
    struct.pack_into(endian + "I", out, 0x28, 0)
    struct.pack_into(endian + "I", out, 0x2C, 0)
    out[HEADER_SIZE:HEADER_SIZE + type_pad] = type_block

    for node in list_order:
        offset = lists_at + list_index[id(node)] * 12
        if node.lists:
            first = list_index[id(node.lists[0])]
            lists_at_child = lists_at + first * 12
            lists_info = (len(node.lists) << 16) | ((lists_at_child - offset) // 4)
        else:
            lists_info = 0
        if node.objects:
            first = object_index[id(node.objects[0])]
            objects_at_child = objects_at + first * 8
            objects_info = (len(node.objects) << 16) | ((objects_at_child - offset) // 4)
        else:
            objects_info = 0
        struct.pack_into(endian + "III", out, offset,
                         name_hash(node.name), lists_info, objects_info)

    for node in object_order:
        offset = objects_at + object_index[id(node)] * 8
        if node.params:
            first = param_index[id(node.params[0])]
            params_at_child = params_at + first * 8
            params_info = (len(node.params) << 16) | ((params_at_child - offset) // 4)
        else:
            params_info = 0
        struct.pack_into(endian + "II", out, offset,
                         name_hash(node.name), params_info)

    for index, (name, value_type, value) in enumerate(param_order):
        offset = params_at + index * 8
        data_offset = data_at + param_value_offset[index]
        delta = data_offset - offset
        if delta % 4:
            raise AampError("build_aamp placed a value off the grid")
        info = (value_type << 24) | (delta // 4)
        struct.pack_into(endian + "II", out, offset, name_hash(name), info)

    out[data_at:data_at + len(pool)] = pool
    return bytes(out)


def apply_changes(data, changes, allow_clone=False):
    """Write a set of float/color changes into a copy of `data`, in place.

    ``changes`` is a list of dictionaries:

        {"path": "Fog/Fog0/End", "value": 120.0, "expected": 60.0}
        {"path": "Fog/Fog0/Color", "component": 3,
         "value": 0.2, "expected": 0.5}

    Each change is only written when the value on disk is exactly the
    ``expected`` original; a missing field, another type, or a different
    original value is skipped and reported, never written blindly.  A shared
    value is skipped too unless ``allow_clone`` is set, in which case it is
    copied to a fresh slot first (see the module docstring).

    Returns ``(new_bytes, applied, skipped)`` where ``applied`` is a list of
    (path, old_value, new_value) and ``skipped`` a list of (path, reason).
    The result is proved with a snapshot taken before and after: the same
    nodes, in the same order, with only the requested values changed.
    """
    buf = bytearray(data)
    before = dict((entry[0], entry) for entry in Aamp(bytes(buf)).snapshot())
    applied = []
    skipped = []
    expected_values = {}
    allowed = set()

    for change in changes:
        path = change.get("path")
        component = int(change.get("component", 0))
        value = float(change["value"])
        expected = change.get("expected")
        try:
            current = Aamp(buf)
            param = current.resolve(path)
            if param.type not in (TYPE_F32, TYPE_COLOR):
                raise AampMissing("%s is %s, not a float or color"
                                  % (path, TYPE_NAMES.get(param.type,
                                                          hex(param.type))))
            old = current._component_value(param, component)
            if expected is not None and not _same_bits(old, expected,
                                                       current.endian):
                raise AampExpected("the value is %r, expected %r"
                                   % (old, expected))
            if current._is_shared(param, component):
                if not allow_clone:
                    raise AampShared("the value is shared with another parameter")
                new_offset, size, padding = current._clone_value(param)
                allowed.add((0x0C, 0x10))
                allowed.add((0x24, 0x28))
                allowed.add((param.offset + 4, param.offset + 8))
                allowed.add((new_offset, len(buf)))
                current = Aamp(buf)
                param = current.resolve(path)
            offset = current._component_offset(param, component)
            allowed.add((offset, offset + 4))
            struct.pack_into(current.endian + "f", buf, offset, value)
            after_param = current.resolve(path)
            expected_values[after_param.coord] = bytes(
                current.value_bytes(after_param))
            applied.append((path, old, value))
        except AampMissing as exc:
            skipped.append((path, str(exc)))
        except AampExpected as exc:
            skipped.append((path, str(exc)))
        except AampShared as exc:
            skipped.append((path, str(exc)))

    after = dict((entry[0], entry) for entry in Aamp(bytes(buf)).snapshot())
    if set(before) != set(after):
        raise AampError("the patch changed the shape of the document")
    for coord, entry in before.items():
        if coord in expected_values:
            if after[coord][4] != expected_values[coord]:
                raise AampError("the patch did not take effect on %s" % coord)
        elif after[coord] != entry:
            raise AampError("the patch touched unexpected node %s" % coord)

    # prove that nothing outside the written bytes moved
    original = bytes(data)
    changed = set()
    for index in range(min(len(original), len(buf))):
        if original[index] != buf[index]:
            changed.add(index)
    if len(buf) > len(original):
        changed.update(range(len(original), len(buf)))
    for start, end in allowed:
        changed.difference_update(range(start, end))
    if changed:
        raise AampError("the patch moved bytes outside the target values")

    return bytes(buf), applied, skipped
