"""Track kits match the door height when BC stocks that kit.

SQ-003505 was a 12'0" TX450 on 3" angle mount. The quote used
TR03-STDAM-14 because a hardcoded height list omitted TR03-STDAM-12
(and several other stocked heights). Step up only when the exact height
is missing or blocked.

The catalog sweep reads bc_items.json itself and expects the shortest
unblocked kit that covers the door. It does not call the production
chooser, so a skipped height fails here.
"""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services.part_number_service import (
    DoorConfiguration,
    PartNumberService,
    parse_stocked_track_kit,
)
from app.services.bc_part_number_mapper import get_bc_mapper


CATALOG = os.path.join(
    os.path.dirname(__file__), "..", "data", "bc_analysis", "bc_items.json",
)

# size, lift, mount, radius. High lift uses the standard-lift kit; the
# extension is a separate line and is checked on its own below.
FAMILIES = [
    (2, "standard", "bracket", 12),
    (2, "standard", "bracket", 15),
    (2, "standard", "angle", 12),
    (2, "standard", "angle", 15),
    (3, "standard", "bracket", None),
    (3, "standard", "angle", None),
    (2, "vertical", "bracket", None),
    (2, "vertical", "angle", None),
    (3, "vertical", "bracket", None),
    (3, "vertical", "angle", None),
    (2, "low_headroom", "bracket", 12),
    (2, "low_headroom", "bracket", 15),
    (2, "low_headroom", "angle", 12),
    (2, "low_headroom", "angle", 15),
    (3, "low_headroom", "bracket", None),
    (3, "low_headroom", "angle", None),
    (2, "high_lift", "bracket", 12),
    (2, "high_lift", "angle", 15),
    (3, "high_lift", "bracket", None),
    (3, "high_lift", "angle", None),
]


def _load_items():
    with open(CATALOG) as handle:
        items = json.load(handle)
    return {item["number"]: item for item in items}


def _index_catalog(items):
    """Heights and SKUs, computed without the production chooser."""
    by_family = {}
    for number, item in items.items():
        if item.get("blocked"):
            continue
        kit = parse_stocked_track_kit(number)
        if kit is None or kit.kind == "low_headroom":
            continue
        mount = "angle" if kit.mount == "AM" else "bracket"
        by_family.setdefault((kit.size, kit.kind, mount), {}).setdefault(
            kit.height_in, {},
        )[kit.radius] = kit.part_number
    lhr = {}
    for number, item in items.items():
        if item.get("blocked"):
            continue
        kit = parse_stocked_track_kit(number)
        if kit is None or kit.kind != "low_headroom":
            continue
        lhr.setdefault(kit.size, {})[kit.height_in] = kit.part_number
    return by_family, lhr


def _expected_numbers(by_family, lhr, size, lift, mount, radius, door_height_in):
    """Shortest covering SKUs, or None when nothing stocked covers the door."""
    lookup_lift = "standard" if lift == "high_lift" else lift
    if lookup_lift == "low_headroom":
        standard = by_family.get((size, "standard", mount), {})
        lhr_heights = lhr.get(size, {})
        common = sorted(
            height for height in set(standard) & set(lhr_heights)
            if height >= door_height_in and _radius_at(standard[height], radius)
        )
        if not common:
            return None
        height = common[0]
        return [
            _radius_at(standard[height], radius),
            lhr_heights[height],
        ]
    heights = by_family.get((size, lookup_lift, mount), {})
    covering = sorted(
        height for height in heights
        if height >= door_height_in and _radius_at(heights[height], radius)
    )
    if not covering:
        return None
    return [_radius_at(heights[covering[0]], radius)]


def _radius_at(by_radius, radius):
    if radius is None:
        return by_radius.get(None) or next(iter(by_radius.values()))
    return by_radius.get(radius)


def _door(height, size, mount, lift, radius):
    commercial = size == 3
    return DoorConfiguration(
        door_type="commercial" if commercial else "residential",
        door_series="TX450" if commercial else "KANATA",
        door_width=146,  # 12'2", under the 18' commercial width limit
        door_height=height,
        door_count=1,
        panel_color="WHITE",
        panel_design="FLUSH",
        track_thickness=str(size),
        track_radius="" if radius is None else str(radius),
        track_mount=mount,
        lift_type=lift,
        high_lift_inches=24 if lift == "high_lift" else None,
    )


def _stocked_heights(by_family, lhr, size, lift, mount, radius):
    lookup_lift = "standard" if lift == "high_lift" else lift
    if lookup_lift == "low_headroom":
        standard = by_family.get((size, "standard", mount), {})
        return sorted(
            height for height in set(lhr.get(size, {})) & set(standard)
            if _radius_at(standard[height], radius)
        )
    family = by_family.get((size, lookup_lift, mount), {})
    return sorted(height for height in family if _radius_at(family[height], radius))


def _numbers(height, size, mount, lift, radius):
    config = _door(height, size, mount, lift, radius)
    parts = PartNumberService()._get_track_parts(config)
    return [part.part_number for part in parts], config


@pytest.fixture(scope="module")
def catalog():
    items = _load_items()
    return items, *_index_catalog(items)


def test_extension_and_half_foot_codes_parse_as_themselves():
    assert parse_stocked_track_kit("TR03-EXT12-00") is None
    assert parse_stocked_track_kit("TR03-STDAM-12").height_in == 144
    assert parse_stocked_track_kit("TR02-STDBM-6612").height_in == 78
    assert parse_stocked_track_kit("TR02-STDBM-7615").height_in == 90
    assert parse_stocked_track_kit("TR02-STDAM-1212").radius == 12
    assert parse_stocked_track_kit("TR03-VLAM-16").kind == "vertical"
    assert parse_stocked_track_kit("TR02-LHR-07").kind == "low_headroom"


def test_sq003505_twelve_foot_angle_mount_stays_on_twelve():
    """TX450 12'2" x 12'0", standard lift, 3", 15" radius, angle mount."""
    numbers, config = _numbers(12 * 12, 3, "angle", "standard", 15)
    assert numbers == ["TR03-STDAM-12"]
    assert config.deviations == []
    assert config.track_mount == "angle"


def test_one_inch_over_twelve_steps_to_fourteen_because_thirteen_is_not_stocked():
    numbers, _config = _numbers(12 * 12 + 1, 3, "angle", "standard", 15)
    assert numbers == ["TR03-STDAM-14"]


@pytest.mark.parametrize("height,expected", [
    (7 * 12, "TR03-STDAM-08"),    # no 7' 3" kit; 8' is stocked, not 10'
    (8 * 12, "TR03-STDAM-08"),
    (9 * 12, "TR03-STDAM-10"),    # no 9' kit
    (11 * 12, "TR03-STDAM-12"),
    (12 * 12, "TR03-STDAM-12"),
    (13 * 12, "TR03-STDAM-14"),
    (15 * 12, "TR03-STDAM-16"),
    (16 * 12, "TR03-STDAM-16"),
    (17 * 12, "TR03-STDAM-18"),
    (24 * 12, "TR03-STDAM-24"),
])
def test_three_inch_angle_heights(height, expected):
    numbers, _config = _numbers(height, 3, "angle", "standard", 15)
    assert numbers == [expected]


@pytest.mark.parametrize("height,expected", [
    (8 * 12, "TR03-STDBM-08"),
    (12 * 12, "TR03-STDBM-12"),
    (16 * 12, "TR03-STDBM-16"),
    (18 * 12, "TR03-STDBM-18"),
    (20 * 12, "TR03-STDBM-20"),
    (22 * 12, "TR03-STDBM-22"),
    (24 * 12, "TR03-STDBM-24"),
])
def test_three_inch_bracket_keeps_bracket_through_twenty_four(height, expected):
    numbers, config = _numbers(height, 3, "bracket", "standard", 15)
    assert numbers == [expected]
    assert config.deviations == []
    assert config.track_mount == "bracket"


@pytest.mark.parametrize("lift,expected", [
    ("standard", ["TR03-STDAM-12"]),
    ("high_lift", ["TR03-STDAM-12"]),
    ("vertical", ["TR03-VLAM-12"]),
    ("low_headroom", ["TR03-STDAM-12", "TR03-LHR-12"]),
])
def test_twelve_foot_three_inch_angle_for_each_lift(lift, expected):
    numbers, _config = _numbers(12 * 12, 3, "angle", lift, 15)
    assert numbers == expected


def test_high_lift_extension_is_extra_and_does_not_grow_the_base_track():
    service = PartNumberService()
    config = _door(12 * 12, 3, "angle", "high_lift", 15)
    base = [part.part_number for part in service._get_track_parts(config)]
    extension = [part.part_number for part in service._get_highlift_parts(config)]
    assert base == ["TR03-STDAM-12"]
    assert "TR03-EXT2-00" in extension
    # 3" has no 1' extension kit, so 12" of high lift uses the 2' kit.
    short = _door(12 * 12, 3, "angle", "high_lift", 15)
    short.high_lift_inches = 12
    short_ext = [part.part_number for part in service._get_highlift_parts(short)]
    assert "TR03-EXT2-00" in short_ext
    two_inch = _door(8 * 12, 2, "bracket", "high_lift", 12)
    two_inch.high_lift_inches = 12
    assert "TR02-EXT1-00" in [
        part.part_number for part in service._get_highlift_parts(two_inch)
    ]


@pytest.mark.parametrize("radius,expected", [
    (12, "TR02-STDAM-0712"),
    (15, "TR02-STDAM-0715"),
])
def test_seven_foot_two_inch_angle_is_not_stepped_to_eight(radius, expected):
    numbers, _config = _numbers(7 * 12, 2, "angle", "standard", radius)
    assert numbers == [expected]


def test_nine_foot_two_inch_angle_steps_to_the_stocked_ten_foot_kit():
    numbers, _config = _numbers(9 * 12, 2, "angle", "standard", 12)
    assert numbers == ["TR02-STDAM-1012"]


def test_half_foot_two_inch_bracket_kits_are_used_when_they_match():
    six_six, _config = _numbers(6 * 12 + 6, 2, "bracket", "standard", 12)
    seven_six, _config = _numbers(7 * 12 + 6, 2, "bracket", "standard", 15)
    one_inch_over, _config = _numbers(6 * 12 + 7, 2, "bracket", "standard", 12)
    assert six_six == ["TR02-STDBM-6612"]
    assert seven_six == ["TR02-STDBM-7615"]
    assert one_inch_over == ["TR02-STDBM-0712"]


def test_seven_foot_vertical_two_inch_steps_to_eight_because_seven_is_not_stocked():
    numbers, _config = _numbers(7 * 12, 2, "bracket", "vertical", 12)
    assert numbers == ["TR02-VLBM-08"]


def test_nine_foot_low_headroom_steps_both_lines_to_ten():
    numbers, _config = _numbers(9 * 12, 2, "bracket", "low_headroom", 12)
    assert numbers == ["TR02-STDBM-1012", "TR02-LHR-10"]


def test_seven_foot_low_headroom_angle_is_not_stepped_to_eight():
    numbers, _config = _numbers(7 * 12, 2, "angle", "low_headroom", 15)
    assert numbers == ["TR02-STDAM-0715", "TR02-LHR-07"]


def test_commercial_over_fourteen_feet_still_upgrades_two_inch_track_to_three():
    config = DoorConfiguration(
        door_type="commercial",
        door_series="TX450",
        door_width=120,
        door_height=15 * 12,
        door_count=1,
        panel_color="WHITE",
        panel_design="FLUSH",
        track_thickness="2",
        track_radius="15",
        track_mount="bracket",
        lift_type="standard",
    )
    parts = PartNumberService()._get_track_parts(config)
    assert [part.part_number for part in parts] == ["TR03-STDBM-16"]
    assert config.track_mount == "bracket"
    assert not any(item["kind"] == "silent_substitution" for item in config.deviations)


def test_craft_stays_on_the_two_tr25_kits():
    """Craft only has a 7' and an 8' 20" kit. Taller Craft doors use the 8' kit."""
    service = PartNumberService()

    def craft(height):
        config = DoorConfiguration(
            door_type="residential",
            door_series="CRAFT",
            door_width=96,
            door_height=height,
            door_count=1,
            panel_color="WHITE",
            panel_design="FLUSH",
            track_thickness="2",
            track_radius="20",
            track_mount="bracket",
        )
        return service._get_track_parts(config)[0].part_number

    assert craft(7 * 12) == "TR25-00001-00"
    assert craft(7 * 12 + 1) == "TR25-00003-00"
    assert craft(12 * 12) == "TR25-00003-00"


def test_blocked_exact_height_steps_up_to_the_next_unblocked_kit(monkeypatch):
    items = {
        "TR03-EXT12-00": {
            "number": "TR03-EXT12-00", "blocked": False,
            "displayName": "extension, not a base kit",
        },
        "TR03-STDAM-08": {"number": "TR03-STDAM-08", "blocked": False},
        "TR03-STDAM-12": {"number": "TR03-STDAM-12", "blocked": True},
        "TR03-STDAM-14": {"number": "TR03-STDAM-14", "blocked": False},
        "TR03-STDAM-16": {"number": "TR03-STDAM-16", "blocked": False},
    }

    class _Mapper:
        bc_items = items

        def get_track_assembly(self, **kwargs):
            raise AssertionError(f"catalog had a covering kit, constructed {kwargs}")

    monkeypatch.setattr(
        "app.services.part_number_service.get_bc_mapper", lambda: _Mapper(),
    )
    numbers, _config = _numbers(12 * 12, 3, "angle", "standard", 15)
    assert numbers == ["TR03-STDAM-14"]

    items["TR03-STDAM-12"]["blocked"] = False
    numbers, _config = _numbers(12 * 12, 3, "angle", "standard", 15)
    assert numbers == ["TR03-STDAM-12"]


def test_blocked_string_is_treated_as_not_stocked(monkeypatch):
    items = {
        "TR03-STDAM-12": {"number": "TR03-STDAM-12", "blocked": "All"},
        "TR03-STDAM-14": {"number": "TR03-STDAM-14", "blocked": ""},
    }

    class _Mapper:
        bc_items = items

        def get_track_assembly(self, **kwargs):
            raise AssertionError(kwargs)

    monkeypatch.setattr(
        "app.services.part_number_service.get_bc_mapper", lambda: _Mapper(),
    )
    numbers, _config = _numbers(12 * 12, 3, "angle", "standard", 15)
    assert numbers == ["TR03-STDAM-14"]


@pytest.mark.parametrize("size,lift,mount,radius", FAMILIES)
def test_every_stocked_height_is_quoted_for_a_door_of_that_height(
    catalog, size, lift, mount, radius,
):
    _items, by_family, lhr = catalog
    heights = _stocked_heights(by_family, lhr, size, lift, mount, radius)
    assert heights, f"no stocked kits for {size}\" {lift} {mount}"
    for height in heights:
        expected = _expected_numbers(by_family, lhr, size, lift, mount, radius, height)
        numbers, config = _numbers(height, size, mount, lift, radius)
        assert numbers == expected, (
            f"{size}\" {lift} {mount} radius={radius} door {height}\" "
            f"got {numbers}, expected {expected}"
        )
        assert config.track_mount == mount
        assert not any(item["kind"] == "silent_substitution" for item in config.deviations)


@pytest.mark.parametrize("size,lift,mount,radius", FAMILIES)
def test_one_inch_over_a_stocked_height_uses_the_next_kit_only(
    catalog, size, lift, mount, radius,
):
    _items, by_family, lhr = catalog
    heights = _stocked_heights(by_family, lhr, size, lift, mount, radius)
    for height, nxt in zip(heights, heights[1:]):
        door = height + 1
        if door == nxt:
            continue
        expected = _expected_numbers(by_family, lhr, size, lift, mount, radius, door)
        numbers, config = _numbers(door, size, mount, lift, radius)
        assert numbers == expected
        assert numbers != _expected_numbers(
            by_family, lhr, size, lift, mount, radius, height,
        )
        assert config.track_mount == mount


def test_door_taller_than_every_kit_is_not_given_a_shorter_kit(catalog):
    numbers, config = _numbers(30 * 12, 3, "angle", "standard", 15)
    assert numbers == ["TR03-STDAM-30"]
    assert config.track_mount == "angle"
    assert "TR03-STDAM-30" not in catalog[0]
    # Bracket past 24' falls back to angle and says so. It still must not
    # quote a kit shorter than the door.
    numbers, config = _numbers(30 * 12, 3, "bracket", "standard", 15)
    assert numbers == ["TR03-STDAM-30"]
    assert config.track_mount == "angle"
    assert config.deviations[0]["kind"] == "silent_substitution"


def test_stocked_twelve_foot_angle_kit_is_unblocked_in_the_catalog():
    item = get_bc_mapper().bc_items["TR03-STDAM-12"]
    assert item["blocked"] is False
    assert "12" in item["displayName"]
