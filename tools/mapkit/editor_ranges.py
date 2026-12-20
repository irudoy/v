"""Bind editor writes and immutable axis labels to exact ROM storage."""

from functools import lru_cache
import math
import xml.etree.ElementTree as ET

from patches import calibration_ranges, rom_checksums, runtime_targets


STORAGE_BYTES = {
    "uint8": 1,
    "int8": 1,
    "uint16": 2,
    "int16": 2,
    "uint32": 4,
    "int32": 4,
}


@lru_cache(maxsize=None)
def writable_ranges(rom):
    """Return calibration storage and the records transferred in a profile."""
    if rom not in runtime_targets.SUPPORTED_ROMS:
        checksum_layout = rom_checksums.layout_for_rom(rom)
        return tuple((item.start, item.end) for item in calibration_ranges.stock_window(checksum_layout))
    target = runtime_targets.load_runtime_target(rom)
    records = []
    if target.rolling_layout is not None:
        records.append(target.rolling_layout.configuration)
    if target.rotational_idle_layout is not None:
        records.append(target.rotational_idle_layout.configuration)
    return tuple((item.start, item.end) for item in (
        *calibration_ranges.load(rom).ranges, *records
    ))


def contains(ranges, address, size):
    return size > 0 and any(start <= address and address + size <= end
                            for start, end in ranges)


def axis_labels(image, axis):
    """Convert exact stock points through the validated axis expression."""
    expression = axis.get("scale_expr") or "x"
    labels = []
    for raw in image.values(axis["addr"], axis["len"], axis["storagetype"]):
        value = eval(expression, {"__builtins__": {}}, {"x": raw})
        if not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"{image.rom}: invalid axis label at {axis['addr']}")
        labels.append(format(value, ".15g"))
    return labels


def bind_axes(rom, image, axes, addresses):
    """Keep protected ROM axes as stock labels without writable addresses."""
    ranges = writable_ranges(rom)
    result = dict(axes)
    for address in addresses:
        axis = axes[address]
        size = axis["len"] * STORAGE_BYTES[axis["storagetype"]]
        if not contains(ranges, int(address, 16), size):
            result[address] = dict(axis, read_only_values=axis_labels(image, axis))
    return result


def require_coverage(rom, xml, ranges=None):
    """Check every complete writable extent in rendered compatibility XML."""
    ranges = writable_ranges(rom) if ranges is None else ranges

    def require(address, size, name):
        if not contains(ranges, address, size):
            raise ValueError(
                f"{rom}: editable {name} at {address:#x} ({size} bytes) "
                "is outside builder calibration, profile, or stock calibration ranges"
            )

    for table in ET.fromstring(xml).iter("table"):
        if "storageaddress" not in table.attrib:
            continue
        address = int(table.get("storageaddress"), 16)
        if table.get("type") == "Switch":
            size = max(len(bytes.fromhex(state.get("data")))
                       for state in table.findall("state"))
        else:
            size = (STORAGE_BYTES[table.get("storagetype")]
                    * int(table.get("sizex", "1")) * int(table.get("sizey", "1")))
        require(address, size, f"RomRaider {table.get('name')}")


def require_json_coverage(rom, rom_entry, ranges=None):
    """Check every complete writable extent in a primary JSON ROM definition."""
    ranges = writable_ranges(rom) if ranges is None else ranges

    def require(address, size, name):
        if not contains(ranges, address, size):
            raise ValueError(
                f"{rom}: editable {name} at {address:#x} ({size} bytes) "
                "is outside builder calibration, profile, or stock calibration ranges"
            )

    for table in rom_entry.get("tables", ()):
        address = table.get("address")
        if table.get("type") == "Switch":
            states = table.get("states") or ()
            if states and any(state.get("segments") for state in states):
                for state in states:
                    for seg_idx, seg in enumerate(state.get("segments") or ()):
                        seg_addr = seg["address"]
                        seg_size = len(bytes.fromhex(seg["data_hex"]))
                        require(
                            seg_addr,
                            seg_size,
                            f"JSON {table.get('name')} segment #{seg_idx}",
                        )
            elif address is not None:
                size = max(
                    len(bytes.fromhex(state["data_hex"]))
                    for state in states
                )
                require(address, size, f"JSON {table.get('name')}")
                for mirror_addr in table.get("mirrors", ()):
                    require(mirror_addr, size, f"JSON {table.get('name')} mirror")
        elif address is not None:
            size = (
                STORAGE_BYTES[table["storage_type"]]
                * int(table.get("size_x", 1))
                * int(table.get("size_y", 1))
            )
            require(address, size, f"JSON {table.get('name')}")
            for mirror_addr in table.get("mirrors", ()):
                require(mirror_addr, size, f"JSON {table.get('name')} mirror")
        for axis_key in ("x_axis", "y_axis"):
            axis = table.get(axis_key)
            if not axis or axis.get("kind") != "rom" or axis.get("address") is None:
                continue
            axis_size = STORAGE_BYTES[axis["storage_type"]] * int(axis["length"])
            require(
                axis["address"],
                axis_size,
                f"JSON {table.get('name')} {axis_key}",
            )
            for mirror_addr in axis.get("mirrors", ()):
                require(
                    mirror_addr,
                    axis_size,
                    f"JSON {table.get('name')} {axis_key} mirror",
                )
