"""
Spring Calculator Service
Calculates torsion spring specifications using exact Canimex methodology.

Based on Canimex Cable Drum Catalog formulas:
- IPPT = Multiplier × Door Weight
- MIP per spring = (IPPT × Turns) / Spring Quantity
- Active Coils = (Spring Quantity × Divider) / IPPT
- Total Spring Length = Active Coils + Dead Coil Factor

Reference: Canimex Cable Drum Catalog DT0008-R02EN, Appendix 2 (Page 96)
"""

import math
import os
import json
import logging
from typing import Dict, List, Any, Optional, Tuple
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

# ============================================================================
# DATA PATHS
# ============================================================================

# Data directory - look for spring-calculator data
# __file__ is backend/app/services/spring_calculator_service.py
SERVICES_DIR = Path(__file__).parent  # -> backend/app/services/
BACKEND_DIR = SERVICES_DIR.parent.parent  # -> backend/
BASE_DIR = BACKEND_DIR.parent  # -> bc-ai-agent/
# Priority 1: Bundled with service code (survives Docker volume mounts on /app/data)
BUNDLED_DATA = SERVICES_DIR / "spring_calc_data"
# Priority 2: Sibling spring-calculator project
SPRING_CALC_DATA = BASE_DIR.parent / "spring-calculator" / "data"
# Priority 3: backend/data/spring-calculator (may be hidden by Docker volume)
LOCAL_DATA = BACKEND_DIR / "data" / "spring-calculator"

def get_data_path() -> Path:
    """Get the path to spring calculator data files."""
    if BUNDLED_DATA.exists():
        return BUNDLED_DATA
    elif SPRING_CALC_DATA.exists():
        return SPRING_CALC_DATA
    elif LOCAL_DATA.exists():
        return LOCAL_DATA
    else:
        raise FileNotFoundError(
            f"Spring calculator data not found at {BUNDLED_DATA}, {SPRING_CALC_DATA}, or {LOCAL_DATA}"
        )


# ============================================================================
# SPRING WEIGHT TABLE (Appendix 4)
# Weight per inch by wire diameter and coil diameter
# ============================================================================

def _load_spring_weights() -> Dict[float, Dict[float, float]]:
    """Load spring weight (lb/inch) from JSON file."""
    for base in [BUNDLED_DATA, LOCAL_DATA, SPRING_CALC_DATA]:
        path = base / "reference" / "spring-weights.json"
        if path.exists():
            with open(path) as f:
                raw = json.load(f)
            table = {}
            for entry in raw.get("entries", []):
                wire = entry["wireDiameter"]
                table[wire] = {}
                for coil_str, weight in entry.get("weightByCoilDiameter", {}).items():
                    table[wire][float(coil_str)] = weight
            return table
    logger.warning("Spring weights data not found")
    return {}

SPRING_WEIGHTS = _load_spring_weights()


# ============================================================================
# CANIMEX APPENDIX 2 - DIVIDER AND DEAD COIL FACTOR TABLE
# Exact values from Page 96 of Canimex Cable Drum Catalog
# ============================================================================

CANIMEX_DIVIDERS = {
    # Wire Diameter -> {Coil Diameter -> Divider Value}
    0.1480: {1.75: 110.3},
    0.1620: {1.75: 172.0},
    0.1770: {1.75: 265.7},
    0.1875: {1.75: 352.5, 2.0: 312.7},  # 2.0 extrapolated for non-Canimex suppliers
    0.1920: {1.75: 395.9, 2.0: 350.8, 2.5: 285.6},
    0.2070: {1.75: 572.3, 2.0: 507.5, 2.5: 413.7},
    0.2187: {1.75: 748.9, 2.0: 664.5, 2.5: 542.3},
    0.2253: {1.75: 866.1, 2.0: 768.8, 2.5: 627.7, 2.625: 600.2, 3.375: 475.2},
    0.2344: {1.75: 1050.8, 2.0: 933.3, 2.5: 762.6, 2.625: 729.3, 3.375: 577.7},
    0.2375: {1.75: 1120.4, 2.0: 995.2, 2.5: 813.5, 2.625: 777.9, 3.375: 616.4},
    0.2437: {1.75: 1270.5, 2.0: 1129.0, 2.5: 923.2, 2.625: 883.0, 3.375: 700.0},
    0.2500: {1.75: 1438.9, 2.0: 1279.1, 2.5: 1046.5, 2.625: 1001.0, 3.375: 793.9, 3.5: 767.4, 3.625: 742.7, 3.75: 719.5},
    0.2625: {1.75: 1825.1, 2.0: 1623.4, 2.5: 1329.6, 2.625: 1272.0, 3.375: 1009.8, 3.5: 976.2, 3.625: 944.8, 3.75: 915.4},
    0.2730: {1.75: 2209.0, 2.0: 1966.0, 2.5: 1611.5, 2.625: 1542.0, 3.375: 1225.0, 3.5: 1184.4, 3.625: 1146.4, 3.75: 1110.8},
    0.2812: {1.75: 2550.9, 2.0: 2271.4, 2.5: 1863.0, 2.625: 1782.9, 3.375: 1417.2, 3.5: 1370.3, 3.625: 1326.5, 3.75: 1285.3},
    0.2830: {1.75: 2631.3, 2.0: 2343.1, 2.5: 1922.2, 2.625: 1839.5, 3.375: 1462.4, 3.5: 1414.1, 3.625: 1368.8, 3.75: 1326.4},
    0.2890: {1.75: 2913.7, 2.0: 2595.5, 2.5: 2130.2, 2.625: 2038.8, 3.375: 1621.5, 3.5: 1568.0, 3.625: 1517.9, 3.75: 1470.9, 4.5: 1240.6, 5.25: 1072.6, 5.875: 963.8, 6.0: 944.7, 7.625: 750.7},
    0.2950: {1.75: 3219.5, 2.0: 2868.8, 2.5: 2355.6, 2.625: 2254.8, 3.375: 1794.0, 3.5: 1734.9, 3.625: 1679.6, 3.75: 1627.7, 4.5: 1373.1, 5.25: 1187.4, 5.875: 1067.1, 6.0: 1045.9, 7.625: 831.3},
    0.2970: {2.5: 2434.8, 2.625: 2330.6, 3.375: 1854.6, 3.5: 1793.6, 3.625: 1736.4, 3.75: 1682.8, 4.5: 1419.7, 5.25: 1227.7, 5.875: 1103.4, 6.0: 1081.5, 7.625: 859.6},
    0.3065: {2.5: 2840.3, 2.625: 2719.2, 3.375: 2165.2, 3.5: 2094.1, 3.625: 2027.5, 3.75: 1965.1, 4.5: 1658.4, 5.25: 1434.6, 5.875: 1289.5, 6.0: 1264.0, 7.625: 1005.0},
    0.3125: {2.5: 3122.7, 2.625: 2989.8, 3.375: 2381.7, 3.5: 2303.6, 3.625: 2230.5, 3.75: 2161.9, 4.5: 1825.0, 5.25: 1578.9, 5.875: 1419.4, 6.0: 1391.3, 7.625: 1106.5},
    0.3195: {2.5: 3479.8, 2.625: 3332.1, 3.375: 2655.7, 3.5: 2568.7, 3.625: 2487.3, 3.75: 2410.9, 4.5: 2035.8, 5.25: 1761.6, 5.875: 1583.9, 6.0: 1552.5, 7.625: 1235.0},
    0.3310: {2.5: 4135.9, 2.625: 3961.0, 3.375: 3159.4, 3.5: 3056.3, 3.625: 2959.8, 3.75: 2869.1, 4.5: 2423.7, 5.25: 2098.0, 5.875: 1886.7, 6.0: 1849.4, 7.625: 1471.7},
    0.3437: {3.375: 3800.8, 3.5: 3677.2, 3.625: 3561.4, 3.75: 3452.7, 4.5: 2918.1, 5.25: 2526.8, 5.875: 2272.9, 6.0: 2228.1, 7.625: 1773.7},
    0.3625: {3.375: 4935.5, 3.5: 4775.8, 3.625: 4626.1, 3.75: 4485.5, 4.5: 3793.6, 5.25: 3286.7, 5.875: 2957.4, 6.0: 2899.3, 7.625: 2309.4},
    0.3750: {3.375: 5827.7, 3.5: 5639.7, 3.625: 5463.5, 3.75: 5297.9, 4.5: 4482.9, 5.25: 3885.1, 5.875: 3496.6, 6.0: 3428.1, 7.625: 2731.7},
    0.3875: {3.375: 6843.1, 3.5: 6623.1, 3.625: 6416.8, 3.75: 6222.9, 4.5: 5268.0, 5.25: 4567.2, 5.875: 4111.3, 6.0: 4030.9, 7.625: 3213.4},
    0.3938: {3.375: 7405.4, 3.5: 7167.7, 3.625: 6944.7, 3.75: 6735.2, 4.5: 5703.0, 5.25: 4945.2, 5.875: 4452.1, 6.0: 4365.1, 7.625: 3480.5},
    0.4062: {3.375: 8618.7, 3.5: 8342.9, 3.625: 8084.2, 3.75: 7841.1, 4.5: 6642.4, 5.25: 5761.7, 5.875: 5188.4, 6.0: 5087.1, 7.625: 4057.8},
    0.4218: {5.25: 6937.2, 5.875: 6248.7, 6.0: 6127.0, 7.625: 4889.7},
    0.4305: {5.25: 7671.0, 5.875: 6910.7, 6.0: 6776.3, 7.625: 5409.4},
    0.4375: {5.25: 8305.1, 5.875: 7482.8, 6.0: 7337.5, 7.625: 5858.6},
    0.4531: {5.875: 8893.5, 7.625: 6966.8},
    0.4615: {5.875: 9736.0, 7.625: 7629.1},
    0.4687: {5.875: 10507.7, 7.625: 8235.7},
    0.4844: {5.875: 12358.8, 7.625: 9691.8},
    0.4900: {5.875: 13078.4, 7.625: 10258.1},
    0.5000: {5.875: 14445.9, 7.625: 11334.4},
}

# Dead Coil Factors by Wire Diameter
# Factor 1: Use when coil diameter < 3.5"
# Factor 2: Use when coil diameter >= 3.5"
CANIMEX_DEAD_COIL_FACTORS = {
    0.1480: (0.74, 0.44), 0.1620: (0.81, 0.49), 0.1770: (0.89, 0.53),
    0.1875: (0.94, 0.56), 0.1920: (0.96, 0.58), 0.2070: (1.04, 0.62),
    0.2187: (1.09, 0.66), 0.2253: (1.13, 0.68), 0.2344: (1.17, 0.70),
    0.2375: (1.19, 0.71), 0.2437: (1.22, 0.73), 0.2500: (1.25, 0.75),
    0.2625: (1.31, 0.79), 0.2730: (1.37, 0.82), 0.2812: (1.41, 0.84),
    0.2830: (1.42, 0.85), 0.2890: (1.45, 0.87), 0.2950: (1.48, 0.89),
    0.2970: (1.49, 0.89), 0.3065: (1.53, 0.92), 0.3125: (1.56, 0.94),
    0.3195: (1.60, 0.96), 0.3310: (1.66, 0.99), 0.3437: (1.72, 1.03),
    0.3625: (1.81, 1.09), 0.3750: (1.88, 1.13), 0.3875: (1.94, 1.16),
    0.3938: (1.97, 1.18), 0.4062: (2.03, 1.22), 0.4218: (2.11, 1.27),
    0.4305: (2.15, 1.29), 0.4375: (2.19, 1.31), 0.4531: (2.27, 1.36),
    0.4615: (2.31, 1.38), 0.4687: (2.34, 1.41), 0.4844: (2.42, 1.45),
    0.4900: (2.45, 1.47), 0.5000: (2.50, 1.50),
}

# MIP Capacity Table (Appendix 1)
# Wire Diameter -> {Cycle Life -> MIP Capacity}
CANIMEX_MIP_CAPACITY = {
    0.1480: {10000: 83, 15000: 77, 25000: 69, 50000: 60, 100000: 51},
    0.1620: {10000: 107, 15000: 99, 25000: 89, 50000: 77, 100000: 66},
    0.1770: {10000: 137, 15000: 127, 25000: 114, 50000: 98, 100000: 85},
    0.1875: {10000: 161, 15000: 149, 25000: 134, 50000: 115, 100000: 99},
    0.1920: {10000: 172, 15000: 159, 25000: 143, 50000: 123, 100000: 106},
    0.2070: {10000: 212, 15000: 196, 25000: 177, 50000: 152, 100000: 131},
    0.2187: {10000: 247, 15000: 229, 25000: 206, 50000: 177, 100000: 153},
    0.2253: {10000: 268, 15000: 249, 25000: 224, 50000: 193, 100000: 166},
    0.2344: {10000: 298, 15000: 276, 25000: 249, 50000: 214, 100000: 184},
    0.2375: {10000: 311, 15000: 288, 25000: 260, 50000: 223, 100000: 192},
    0.2437: {10000: 337, 15000: 309, 25000: 279, 50000: 240, 100000: 206},
    0.2500: {10000: 358, 15000: 332, 25000: 300, 50000: 257, 100000: 222},
    0.2625: {10000: 411, 15000: 381, 25000: 343, 50000: 295, 100000: 254},
    0.2730: {10000: 458, 15000: 425, 25000: 383, 50000: 329, 100000: 283},
    0.2812: {10000: 506, 15000: 470, 25000: 424, 50000: 364, 100000: 313},
    0.2830: {10000: 506, 15000: 470, 25000: 424, 50000: 364, 100000: 313},
    0.2890: {10000: 537, 15000: 498, 25000: 449, 50000: 386, 100000: 332},
    0.2950: {10000: 569, 15000: 527, 25000: 476, 50000: 408, 100000: 352},
    0.2970: {10000: 580, 15000: 537, 25000: 485, 50000: 416, 100000: 358},
    0.3065: {10000: 633, 15000: 587, 25000: 529, 50000: 454, 100000: 391},
    0.3125: {10000: 668, 15000: 619, 25000: 559, 50000: 480, 100000: 413},
    0.3195: {10000: 710, 15000: 659, 25000: 594, 50000: 510, 100000: 439},
    0.3310: {10000: 784, 15000: 727, 25000: 656, 50000: 563, 100000: 485},
    0.3437: {10000: 871, 15000: 808, 25000: 729, 50000: 626, 100000: 538},
    0.3625: {10000: 1011, 15000: 937, 25000: 845, 50000: 726, 100000: 625},
    0.3750: {10000: 1111, 15000: 1030, 25000: 929, 50000: 798, 100000: 687},
    0.3875: {10000: 1200, 15000: 1113, 25000: 1004, 50000: 862, 100000: 742},
    0.3938: {10000: 1273, 15000: 1181, 25000: 1065, 50000: 914, 100000: 787},
    0.4062: {10000: 1388, 15000: 1287, 25000: 1161, 50000: 997, 100000: 858},
    0.4218: {10000: 1542, 15000: 1430, 25000: 1290, 50000: 1108, 100000: 953},
    0.4305: {10000: 1633, 15000: 1514, 25000: 1366, 50000: 1173, 100000: 1009},
    0.4375: {10000: 1708, 15000: 1584, 25000: 1428, 50000: 1227, 100000: 1056},
    0.4531: {10000: 1883, 15000: 1746, 25000: 1575, 50000: 1352, 100000: 1164},
    0.4615: {10000: 1982, 15000: 1838, 25000: 1658, 50000: 1424, 100000: 1225},
    0.4687: {10000: 2070, 15000: 1919, 25000: 1731, 50000: 1486, 100000: 1279},
    0.4844: {10000: 2269, 15000: 2104, 25000: 1898, 50000: 1630, 100000: 1403},
    0.4900: {10000: 2343, 15000: 2173, 25000: 1960, 50000: 1683, 100000: 1448},
    0.5000: {10000: 2479, 15000: 2299, 25000: 2073, 50000: 1780, 100000: 1532},
}

# Standard cycle-life columns on the Canimex MIP chart, low to high.
STANDARD_CYCLE_LIVES = (10000, 15000, 25000, 50000, 100000)
# 20,000 is not a Canimex column. It is log-interpolated between 15,000 and
# 25,000 so the stress curve has the usual DASMA anchor and still passes
# through the MIP chart the sizer uses. Oil-tempered and galvanized wire
# share this curve: the catalog does not publish a second one, and the
# fatigue rating in the door industry is the oil-tempered wire.
CYCLE_LIFE_ANCHORS = (10000, 15000, 20000, 25000, 50000, 100000)
MAX_EXTRAPOLATED_CYCLES = 1_000_000
# Open Distribution stocks these IDs only. 1-3/4" is not carried.
SOLD_COIL_IDS = (2.0, 2.625, 3.75, 6.0)
COIL_CONVERSION_NOTE = (
    'Open Distribution does not carry 1-3/4" ID springs. '
    "Converted to the nearest 2\" set."
)


def is_unsold_coil(coil: float) -> bool:
    return coil is not None and abs(float(coil) - 1.75) < 0.02


def sold_coil(coil: float) -> float:
    """Map a 1-3/4\" ID onto the nearest coil we sell, which is 2\"."""
    if coil is None or is_unsold_coil(coil):
        return 2.0
    return float(coil)

# .393 / .3938 is a special-order wire Joey almost never wants on a quote.
# Matched loosely so both the BC .393 code and the Canimex .3938 row hit.
WIRE_393_TARGETS = (0.393, 0.3938)


# ============================================================================
# DRUM MULTIPLIER TABLE LOADER
# Loads exact Canimex data from JSON files extracted from Cable Drum Catalog PDFs
# ============================================================================

def _find_drum_dir(lift_type: str) -> Optional[Path]:
    """Find drum data directory, checking bundled path first."""
    for base in [BUNDLED_DATA, LOCAL_DATA, SPRING_CALC_DATA]:
        d = base / "drums" / lift_type
        if d.exists():
            return d
    return None


def _load_standard_lift_drums() -> dict:
    """Load standard-lift drum multiplier data from JSON files."""
    data_dir = _find_drum_dir("standard-lift")
    if not data_dir:
        logger.warning(f"Standard-lift drum data directory not found")
        return {}

    drums = {}
    for json_file in sorted(data_dir.glob("*.json")):
        drum_name = json_file.stem  # e.g., "D400-96"
        with open(json_file) as f:
            raw = json.load(f)

        # Convert JSON format to internal format:
        # {height_int: {radius_int: (multi, turns)}}
        table = {}
        for height_str, radius_data in raw.get("table", {}).items():
            height = int(height_str)
            table[height] = {}
            for key, value in radius_data.items():
                if key == "pitch_factor":
                    continue
                # Low-headroom is its own (multiplier, turns) column. Using the
                # 12" or 15" radius row here sizes the springs for the wrong
                # cable travel.
                if key == "lhr":
                    table[height]["lhr"] = (value[0], value[1])
                    continue
                radius = int(key)
                table[height][radius] = (value[0], value[1])

        drums[drum_name] = {
            "type": "standard-lift",
            "min_height": raw.get("min_height", 0),
            "max_height": raw.get("max_height", 0),
            "table": table
        }
        logger.debug(f"Loaded standard drum {drum_name}: {len(table)} heights")

    return drums


def _load_high_lift_drums() -> dict:
    """Load high-lift drum multiplier data from JSON files."""
    data_dir = _find_drum_dir("high-lift")
    if not data_dir:
        logger.warning(f"High-lift drum data directory not found")
        return {}

    drums = {}
    for json_file in sorted(data_dir.glob("*.json")):
        drum_name = json_file.stem  # e.g., "D400-54"
        with open(json_file) as f:
            raw = json.load(f)

        if raw.get("type") != "high-lift":
            continue

        # Convert JSON format to internal format:
        # {hl_int: {height_int: (multi, turns)}}
        table = {}
        for hl_str, height_data in raw.get("table", {}).items():
            hl = int(hl_str)
            table[hl] = {}
            for height_str, value in height_data.items():
                height = int(height_str)
                table[hl][height] = (value[0], value[1])

        drums[drum_name] = {
            "type": "high-lift",
            "min_height": raw.get("min_height", 0),
            "max_height": raw.get("max_height", 0),
            "max_hi_lift": raw.get("max_hi_lift", 0),
            "table": table
        }
        logger.debug(f"Loaded HL drum {drum_name}: {len(table)} HL rows")

    return drums


def _load_vertical_lift_drums() -> dict:
    """Load vertical-lift drum multiplier data from JSON files."""
    data_dir = _find_drum_dir("vertical-lift")
    if not data_dir:
        logger.warning(f"Vertical-lift drum data directory not found")
        return {}

    drums = {}
    for json_file in sorted(data_dir.glob("*.json")):
        with open(json_file) as f:
            raw = json.load(f)

        if raw.get("type") != "vertical-lift":
            continue

        # VL drums: door_calculator uses names without "D" prefix (e.g., "850-132")
        model = raw.get("model", json_file.stem)
        drum_name = model.lstrip("D") if model.startswith("D") else model

        # Convert array format to internal dict format:
        # {height_int: (multi, turns)}
        table = {}
        for entry in raw.get("multiplierTable", []):
            height = entry["doorHeight"]
            table[height] = (entry["multiplier"], entry["turns"])

        drums[drum_name] = {
            "type": "vertical-lift",
            "min_height": raw.get("minDoorHeight", 0),
            "max_height": raw.get("maxDoorHeight", 0),
            "table": table
        }
        logger.debug(f"Loaded VL drum {drum_name}: {len(table)} heights")

    return drums


# Load all drum data from JSON files
DRUM_MULTIPLIERS = _load_standard_lift_drums()
HIGH_LIFT_DRUM_MULTIPLIERS = _load_high_lift_drums()
VERTICAL_LIFT_DRUM_MULTIPLIERS = _load_vertical_lift_drums()

# Log what was loaded
_std_count = len(DRUM_MULTIPLIERS)
_hl_count = len(HIGH_LIFT_DRUM_MULTIPLIERS)
_vl_count = len(VERTICAL_LIFT_DRUM_MULTIPLIERS)
logger.info(f"Loaded drum data: {_std_count} standard, {_hl_count} high-lift, {_vl_count} vertical-lift")

# Fallback: if no JSON files found, use minimal hardcoded data
if not DRUM_MULTIPLIERS:
    logger.warning("No standard drum JSON files found, using empty tables")



# ============================================================================
# STRESS TO CYCLE LIFE
# Wahl-corrected bending stress, mapped through the Canimex MIP chart.
# ============================================================================

def wahl_bending_factor(wire_diameter: float, coil_inside_diameter: float) -> float:
    """Wahl curvature correction for a torsion spring in bending.

    Kb = (4C² − C − 1) / (4C(C − 1)), C = D / d.
    D is the mean coil diameter, inside diameter plus wire diameter.
    This is the torsion-spring factor, not the compression-spring Wahl
    factor that adds the 0.615/C direct-shear term.
    """
    d = float(wire_diameter)
    mean = float(coil_inside_diameter) + d
    if d <= 0 or mean <= d:
        raise ValueError("mean coil diameter must be larger than the wire")
    c_ratio = mean / d
    return (4 * c_ratio * c_ratio - c_ratio - 1) / (4 * c_ratio * (c_ratio - 1))


def corrected_bending_stress_psi(
    wire_diameter: float, coil_inside_diameter: float, torque_in_lb: float,
) -> float:
    """Wahl-corrected bending stress, psi.

    σ = Kb × 32 × M / (π × d³), with M in inch-pounds and d in inches.
    """
    d = float(wire_diameter)
    factor = wahl_bending_factor(d, coil_inside_diameter)
    return factor * 32.0 * float(torque_in_lb) / (math.pi * d ** 3)


def _cycles_from_stress(anchors: List[Tuple[int, float]], stress: float) -> float:
    """Log-interpolate cycles. Anchors are (cycles, stress), stress falling."""
    if stress >= anchors[0][1]:
        return _log_interp_cycles(anchors[0], anchors[1], stress)
    if stress <= anchors[-1][1]:
        extrapolated = _log_interp_cycles(anchors[-2], anchors[-1], stress)
        return min(extrapolated, MAX_EXTRAPOLATED_CYCLES)
    for left, right in zip(anchors, anchors[1:]):
        if right[1] <= stress <= left[1]:
            return _log_interp_cycles(left, right, stress)
    return anchors[-1][0]


def _log_interp_cycles(
    left: Tuple[int, float], right: Tuple[int, float], stress: float,
) -> float:
    cycles_a, stress_a = left
    cycles_b, stress_b = right
    if abs(stress_a - stress_b) < 1e-6:
        return float(cycles_a)
    t = (stress_a - stress) / (stress_a - stress_b)
    log_cycles = math.log(cycles_a) + t * (math.log(cycles_b) - math.log(cycles_a))
    return math.exp(log_cycles)


def _round_cycle_estimate(cycles: float) -> int:
    """Nearest 100 cycles. 12,350 displays as 12,400; a 10k boundary stays 10,000."""
    if not cycles or cycles <= 0:
        return 0
    return int(round(cycles / 100.0) * 100)


# ============================================================================
# DATA CLASSES
# ============================================================================

@dataclass
class SpringResult:
    """Result of spring calculation."""
    wire_diameter: float
    coil_diameter: float
    length: float
    active_coils: float
    dead_coil_factor: float
    ippt: float
    mip_per_spring: float
    turns: float
    spring_quantity: int
    cycle_life: int
    drum_model: str
    multiplier: float
    weight: float = 0.0
    part_number: str = ""
    # Highest standard cycle rating whose MIP capacity still covers this
    # spring's MIP. May be above the requested target. 0 when the wire
    # cannot make the lowest (10k) rating.
    achieved_cycles: int = 0
    # Stress-based life from the Wahl-corrected bending stress, rounded to
    # the nearest 100 cycles. This is the expected life of this spring, not
    # the cycle target it was sized to.
    estimated_cycles: int = 0
    corrected_stress_psi: float = 0.0

    def __post_init__(self):
        """Generate part number and calculate weight after initialization."""
        if not self.part_number:
            self.part_number = self._generate_part_number()
        if self.weight == 0.0:
            self.weight = calculate_spring_weight(self.wire_diameter, self.coil_diameter, self.length)

    def _generate_part_number(self) -> str:
        """Generate BC part number for spring."""
        # Format: SP-{wire_code}-{coil_code}-{length}
        wire_code = f"{int(self.wire_diameter * 1000):03d}"
        coil_code = f"{int(self.coil_diameter)}"
        length_code = f"{int(self.length)}"
        return f"SP-{wire_code}-{coil_code}-{length_code}"


def calculate_spring_weight(wire_diameter: float, coil_diameter: float, length: float) -> float:
    """
    Calculate spring weight in lbs from material properties.

    Uses the physics formula matching SSC Spring Engineering:
    - Total coils = length / wire_diameter
    - Weight per coil = wire_cross_section × coil_circumference × steel_density
    - Total weight = total_coils × weight_per_coil

    Simplified: weight = length × π² × wire_diameter × (coil_ID + wire_diameter) × steel_density / 4

    Steel density: 0.2836 lb/in³ (music wire / oil-tempered spring wire)
    """
    import math

    if length <= 0 or wire_diameter <= 0 or coil_diameter <= 0:
        return 0.0

    STEEL_DENSITY = 0.2836  # lb/in³

    mean_coil_diameter = coil_diameter + wire_diameter  # ID + wire = mean diameter
    weight = (
        length
        * math.pi ** 2
        * wire_diameter
        * mean_coil_diameter
        * STEEL_DENSITY
        / 4.0
    )
    return round(weight, 2)


@dataclass
class SpringOptions:
    """Multiple spring options for a door configuration."""
    door_weight: float
    door_height: int
    track_radius: int
    spring_quantity: int
    target_cycles: int
    drum_model: str
    ippt: float
    mip_required: float
    options: List[SpringResult]
    recommended: Optional[SpringResult] = None
    warnings: List[str] = None

    def __post_init__(self):
        if self.warnings is None:
            self.warnings = []


# ============================================================================
# SPRING CALCULATOR SERVICE
# ============================================================================

# Service Spring Corp "Spring Engineering" duplex wire rule (calcDuplex):
# outer takes 65% of a nest's MIP, inner 35%. MIP capacities are SSC's own
# 10,000-cycle values for its stocked wires; other cycle targets divide the
# required MIP by SSC's cycles factor. Values read from the SSC engine.
SSC_DUPLEX_OUTER_SHARE = 0.65
SSC_MAX_ASSEMBLY_MIP = 2000
# Our turns come from Canimex tables rounded to 0.1 (SSC uses unrounded
# geometry), which can push a nest's MIP up to ~0.4% over SSC's. Allow
# 0.5% so a wire SSC accepts isn't bumped a size on rounding alone.
SSC_MIP_ROUNDING_TOLERANCE = 0.005
SSC_MIP_10K = {
    0.2253: 270.24, 0.2343: 301.44, 0.2437: 336.41, 0.25: 361.24,
    0.2625: 413.92, 0.273: 461.78, 0.283: 510.53, 0.289: 541.31,
    0.295: 573.25, 0.3065: 637.8, 0.3125: 673.24, 0.3195: 716.17,
    0.331: 790.43, 0.3437: 877.97, 0.3625: 1018.61, 0.375: 1119.66,
    0.3938: 1283.39, 0.4062: 1399.35, 0.4218: 1554.49, 0.4305: 1645.61,
    0.4375: 1721.35, 0.4531: 1898.11, 0.4615: 1997.93, 0.4687: 2086.11,
    0.49: 2361.5, 0.5: 2498.43,
}
SSC_CYCLES_FACTOR = {
    10000: 1.0, 15000: 0.9168, 25000: 0.8218, 50000: 0.7085, 75000: 0.6496,
    100000: 0.6108, 150000: 0.56, 200000: 0.5265, 250000: 0.5019,
    300000: 0.4827,
}


def ssc_cycles_factor(cycles: int) -> float:
    """SSC cycles factor; linear between SSC's listed cycle targets."""
    keys = sorted(SSC_CYCLES_FACTOR)
    if cycles <= keys[0]:
        return SSC_CYCLES_FACTOR[keys[0]]
    if cycles >= keys[-1]:
        return SSC_CYCLES_FACTOR[keys[-1]]
    for lo, hi in zip(keys, keys[1:]):
        if lo <= cycles <= hi:
            f = (cycles - lo) / (hi - lo)
            return SSC_CYCLES_FACTOR[lo] + f * (SSC_CYCLES_FACTOR[hi] - SSC_CYCLES_FACTOR[lo])
    return 1.0


class SpringCalculatorService:
    """
    Spring calculator using exact Canimex methodology.
    """

    def __init__(self):
        self.dividers = CANIMEX_DIVIDERS
        self.dead_coil_factors = CANIMEX_DEAD_COIL_FACTORS
        self.mip_capacity = CANIMEX_MIP_CAPACITY
        self.drum_multipliers = DRUM_MULTIPLIERS
        self.hl_drum_multipliers = HIGH_LIFT_DRUM_MULTIPLIERS
        self.vl_drum_multipliers = VERTICAL_LIFT_DRUM_MULTIPLIERS

    def calculate_ippt(self, multiplier: float, door_weight: float) -> float:
        """
        Calculate IPPT (Inch Pounds Per Turn).
        Formula: IPPT = Multiplier × Door Weight
        """
        return multiplier * door_weight

    def calculate_mip(self, ippt: float, turns: float, spring_qty: int) -> float:
        """
        Calculate MIP (Maximum Inch Pounds) per spring.
        Formula: MIP = (IPPT × Turns) / Spring Quantity
        """
        return (ippt * turns) / spring_qty

    def calculate_active_coils(self, spring_qty: int, divider: float, ippt: float) -> float:
        """
        Calculate number of active coils.
        Formula: Active Coils = (Spring Quantity × Divider) / IPPT
        """
        if ippt == 0:
            raise ValueError("IPPT cannot be zero")
        return (spring_qty * divider) / ippt

    def calculate_spring_length(self, active_coils: float, dead_coil_factor: float) -> float:
        """
        Calculate total spring length.
        Formula: Total Length = Active Coils + Dead Coil Factor
        """
        return active_coils + dead_coil_factor

    def get_divider(self, wire_diameter: float, coil_diameter: float) -> Optional[float]:
        """Get divider value for wire/coil combination."""
        wire_dividers = self.dividers.get(wire_diameter)
        if wire_dividers is None:
            # Try to find closest wire diameter
            # Tolerance 0.005 accommodates BC inventory wire sizes (e.g. 0.272)
            # matching Canimex engineering sizes (e.g. 0.2730)
            closest_wire = min(self.dividers.keys(), key=lambda w: abs(w - wire_diameter))
            if abs(closest_wire - wire_diameter) <= 0.005:
                wire_dividers = self.dividers[closest_wire]
            else:
                return None

        divider = wire_dividers.get(coil_diameter)
        if divider is None:
            # Try to find closest coil diameter
            available_coils = list(wire_dividers.keys())
            if not available_coils:
                return None
            closest_coil = min(available_coils, key=lambda c: abs(c - coil_diameter))
            if abs(closest_coil - coil_diameter) < 0.01:
                divider = wire_dividers[closest_coil]

        return divider

    def get_dead_coil_factor(self, wire_diameter: float, coil_diameter: float) -> float:
        """Get dead coil factor for wire/coil combination."""
        factors = self.dead_coil_factors.get(wire_diameter)
        if factors is None:
            # Try closest wire
            closest_wire = min(self.dead_coil_factors.keys(), key=lambda w: abs(w - wire_diameter))
            factors = self.dead_coil_factors[closest_wire]

        # Factor 1 for coil < 3.5", Factor 2 for >= 3.5"
        return factors[0] if coil_diameter < 3.5 else factors[1]

    def get_mip_capacity(self, wire_diameter: float, cycle_life: int) -> Optional[float]:
        """Get MIP capacity for wire at given cycle life."""
        mip_table = self.mip_capacity.get(wire_diameter)
        if mip_table is None:
            # Tolerance 0.005 to match BC inventory wire sizes to Canimex sizes
            closest_wire = min(self.mip_capacity.keys(), key=lambda w: abs(w - wire_diameter))
            if abs(closest_wire - wire_diameter) <= 0.005:
                mip_table = self.mip_capacity[closest_wire]
            else:
                return None
        return mip_table.get(cycle_life)

    def select_drum(self, door_height: int, lift_type: str = "standard") -> Optional[str]:
        """Select appropriate drum model for door height."""
        # Standard drums
        for drum_model, drum_data in self.drum_multipliers.items():
            if drum_data["type"] == f"{lift_type}-lift":
                if drum_data["min_height"] <= door_height <= drum_data["max_height"]:
                    return drum_model
        # High-lift drums
        if lift_type == "high":
            for drum_model, drum_data in self.hl_drum_multipliers.items():
                if drum_data["min_height"] <= door_height <= drum_data["max_height"]:
                    return drum_model
        # Vertical-lift drums
        if lift_type == "vertical":
            for drum_model, drum_data in self.vl_drum_multipliers.items():
                if drum_data["min_height"] <= door_height <= drum_data["max_height"]:
                    return drum_model
        return None

    def achieved_cycle_life(self, wire_diameter: float, mip: float) -> int:
        """Highest standard cycle rating whose MIP capacity still covers ``mip``.

        Returns 0 when the wire cannot make 10,000 cycles at this MIP.
        """
        best = 0
        for cycles in STANDARD_CYCLE_LIVES:
            capacity = self.get_mip_capacity(wire_diameter, cycles)
            if capacity is not None and capacity >= mip:
                best = cycles
        return best

    def engineering_wire(self, wire_diameter: float) -> Optional[float]:
        """Chart wire that owns both the MIP row and the divider row."""
        keys = [w for w in self.mip_capacity if w in self.dividers]
        if not keys or wire_diameter is None:
            return None
        if wire_diameter in self.mip_capacity and wire_diameter in self.dividers:
            return wire_diameter
        closest = min(keys, key=lambda w: abs(w - wire_diameter))
        if abs(closest - wire_diameter) <= 0.006:
            return closest
        return None

    def reference_coil(self, wire_diameter: float) -> Optional[float]:
        """Smallest coil ID on the divider chart for this wire.

        The MIP chart is one torque per wire, not per inside diameter. That
        torque is the cycle rating at the smallest ID, where the Wahl factor
        is highest. A larger ID at the same torque is less stressed.
        """
        wire = self.engineering_wire(wire_diameter)
        if wire is None:
            return None
        coils = sorted(self.dividers.get(wire, {}))
        return coils[0] if coils else None

    def allowable_corrected_stress(self, wire_diameter: float, cycles: int) -> Optional[float]:
        """Corrected bending stress (psi) at this wire's MIP for ``cycles``.

        20,000 cycles has no MIP column. Its stress is the log interpolation
        of the 15,000 and 25,000 chart stresses.
        """
        wire = self.engineering_wire(wire_diameter)
        coil = self.reference_coil(wire_diameter)
        if wire is None or coil is None:
            return None
        if cycles == 20000:
            low = self.allowable_corrected_stress(wire, 15000)
            high = self.allowable_corrected_stress(wire, 25000)
            if low is None or high is None:
                return None
            span = math.log(25000) - math.log(15000)
            t = (math.log(20000) - math.log(15000)) / span
            return low + t * (high - low)
        mip = self.get_mip_capacity(wire, cycles)
        if mip is None:
            return None
        return corrected_bending_stress_psi(wire, coil, mip)

    def estimated_cycle_life(
        self, wire_diameter: float, coil_diameter: float, torque_in_lb: float,
    ) -> Tuple[int, float]:
        """(cycles rounded to 100, corrected stress psi) at this torque.

        Torque is the inch-pounds on this spring with the door closed
        (IPPT × turns, split across the springs). Stress is the Wahl-corrected
        bending stress. Cycles are read off the Canimex MIP chart for this
        wire by log-interpolating stress between 10k, 15k, 20k, 25k, 50k
        and 100k. A spring sitting on its 10,000-cycle MIP at the reference
        coil reads 10,000. Past the 100,000-cycle stress the same slope is
        extended, capped at one million cycles.
        """
        if (
            not wire_diameter or not coil_diameter or not torque_in_lb
            or torque_in_lb <= 0 or wire_diameter <= 0
        ):
            return (0, 0.0)
        try:
            stress = corrected_bending_stress_psi(wire_diameter, coil_diameter, torque_in_lb)
        except (ValueError, ZeroDivisionError):
            return (0, 0.0)
        anchors = []
        for cycles in CYCLE_LIFE_ANCHORS:
            allow = self.allowable_corrected_stress(wire_diameter, cycles)
            if allow:
                anchors.append((cycles, allow))
        if len(anchors) < 2:
            return (0, stress)
        cycles = _cycles_from_stress(anchors, stress)
        return (_round_cycle_estimate(cycles), stress)

    def sale_engineering_wire(self, wire_diameter: float) -> float:
        """Canimex table key for the BC SKU this wire is actually sold as.

        0.2344 stays 0.2344 (that row IS the .234 SKU). 0.2375 snaps to the
        .234 SKU and 0.4305 snaps to the .437 SKU — those are different
        engineering sizes, so the caller must recompute length and cycles.
        """
        try:
            from app.services.bc_part_number_mapper import get_bc_mapper
            mapper = get_bc_mapper()
            if not mapper.WIRE_SIZE_CODES:
                return wire_diameter
            code = mapper._get_closest_wire_code(wire_diameter)
            bc_wire = next(w for w, c in mapper.WIRE_SIZE_CODES.items() if c == code)
        except Exception:
            return wire_diameter
        closest = min(self.dividers.keys(), key=lambda w: abs(w - bc_wire))
        if abs(closest - bc_wire) <= 0.006:
            return closest
        return wire_diameter

    def get_drum_data(self, door_height: int, track_radius: int, drum_model: str = None, high_lift_inches: int = 0, low_headroom: bool = False) -> Optional[Tuple[str, float, float]]:
        """
        Get drum multiplier and turns for door height and track radius.

        Args:
            door_height: Door height in inches
            track_radius: Track radius (12 or 15 inches)
            drum_model: Specific drum model (optional, will auto-select if None)
            high_lift_inches: Inches of high lift (0 for standard/vertical)

        Returns: (drum_model, multiplier, turns) or None
        """
        if drum_model is None:
            drum_model = self.select_drum(door_height)

        # Check standard drums
        if drum_model and drum_model in self.drum_multipliers:
            drum_data = self.drum_multipliers[drum_model]
            table = drum_data["table"]
            closest_height = min(table.keys(), key=lambda h: abs(h - door_height))
            if low_headroom:
                radius_data = table[closest_height].get("lhr")
                if radius_data is None:
                    logger.warning(
                        f"{drum_model}: no low-headroom drum row at {closest_height}\" "
                        f"(door {door_height}\") — not using the standard-radius row"
                    )
                    return None
            else:
                radius_data = table[closest_height].get(track_radius)
                if radius_data is None:
                    radius_data = table[closest_height].get(15)
                if radius_data is None:
                    return None
            multiplier, turns = radius_data
            return (drum_model, multiplier, turns)

        # Check high-lift drums
        if drum_model and drum_model in self.hl_drum_multipliers:
            return self._get_hl_drum_data(drum_model, door_height, high_lift_inches)

        # Check vertical-lift drums
        if drum_model and drum_model in self.vl_drum_multipliers:
            return self._get_vl_drum_data(drum_model, door_height)

        return None

    def hl_drum_supports(self, drum_model: str, door_height: int, high_lift_inches: int) -> bool:
        """True when the HL drum's table actually covers this door height + high lift."""
        return self._hl_cell(drum_model, door_height, high_lift_inches) is not None

    def _hl_cell(self, drum_model: str, door_height: int, high_lift_inches: int) -> Optional[Tuple[float, float]]:
        """(multiplier, turns) for an HL drum, or None if outside the drum's data.

        Rounds UP to the next tabulated HL row and door height (more turns, never
        fewer). Anything past the drum's last row is out of range — the drum
        physically can't store that much cable, so we must not clamp to the
        nearest row (that used to quote a 168" HL door off the 120" row).
        """
        drum_data = self.hl_drum_multipliers.get(drum_model)
        if not drum_data:
            return None
        table = drum_data["table"]
        hl_keys = sorted(table.keys())
        max_hl = max(hl_keys[-1], drum_data.get("max_hi_lift") or 0)
        if high_lift_inches > max_hl:
            return None
        row_hl = next((hl for hl in hl_keys if hl >= high_lift_inches), hl_keys[-1])
        height_table = table[row_hl]
        if not height_table:
            return None
        heights = sorted(h for h, v in height_table.items() if v)
        row_h = next((h for h in heights if h >= door_height), None)
        if row_h is None:
            return None
        return height_table[row_h]

    def _get_hl_drum_data(self, drum_model: str, door_height: int, high_lift_inches: int) -> Optional[Tuple[str, float, float]]:
        """Look up high-lift drum multiplier: HL inches -> door height -> (mult, turns)."""
        cell = self._hl_cell(drum_model, door_height, high_lift_inches)
        if cell is None:
            logger.warning(
                f"{drum_model}: {high_lift_inches}\" high lift at {door_height}\" door height "
                f"is outside the drum's data — no multiplier"
            )
            return None
        multiplier, turns = cell
        return (drum_model, multiplier, turns)

    def _get_vl_drum_data(self, drum_model: str, door_height: int) -> Optional[Tuple[str, float, float]]:
        """Look up vertical-lift drum multiplier: door height -> (mult, turns)."""
        drum_data = self.vl_drum_multipliers[drum_model]
        table = drum_data["table"]

        # Round UP to the next tabulated height (more turns, never fewer),
        # like the HL lookup. Below the drum's first row, extrapolate turns
        # down along the drum's own table: nearest-row clamping put a 16'
        # door on the 1350-336's 18' row (14.0 turns vs Service Spring's
        # 13.28; the extrapolation gives 13.3).
        heights = sorted(table)
        if door_height < heights[0]:
            h0 = heights[0]
            h1 = min(heights, key=lambda h: abs(h - (h0 + 24)))
            m0, t0 = table[h0]
            if h1 > h0:
                slope = (table[h1][1] - t0) / (h1 - h0)
                turns = math.ceil((t0 - slope * (h0 - door_height)) * 10 - 1e-9) / 10
                return (drum_model, m0, max(turns, 0.0))
            return (drum_model, m0, t0)
        row = next((h for h in heights if h >= door_height), None)
        if row is None:
            logger.warning(
                f"{drum_model}: {door_height}\" vertical lift is past the drum's data"
            )
            return None
        multiplier, turns = table[row]
        return (drum_model, multiplier, turns)

    def calculate_spring(
        self,
        door_weight: float,
        door_height: int,
        track_radius: int = 15,
        spring_qty: int = 2,
        wire_diameter: float = None,
        coil_diameter: float = 2.0,
        target_cycles: int = 10000,
        drum_model: str = None,
        high_lift_inches: int = 0,
        low_headroom: bool = False,
        sold_coils_only: bool = True,
    ) -> Optional[SpringResult]:
        """
        Calculate spring specifications for a door.

        ``sold_coils_only=False`` keeps an unsold coil ID (1-3/4") as asked,
        for engineering checks against Service Spring's calculator. Quotes
        leave it True.

        Args:
            door_weight: Door weight in lbs
            door_height: Door height in inches
            track_radius: Track radius (12 or 15 inches)
            spring_qty: Number of springs (1 or 2)
            wire_diameter: Wire diameter (optional, will auto-select if None)
            coil_diameter: Coil inside diameter (default 2.0")
            target_cycles: Target cycle life (10000, 15000, 25000, 50000, 100000)
            drum_model: Specific drum model (optional, will auto-select if None)
            high_lift_inches: Inches of high lift (for HL drum lookup)

        Returns:
            SpringResult with complete spring specifications
        """
        # Enforce minimum 10,000 cycle standard
        if target_cycles < 10000:
            target_cycles = 10000
        # 1-3/4" is not carried. A request for that ID is calculated on 2".
        if sold_coils_only and is_unsold_coil(coil_diameter):
            coil_diameter = 2.0

        # Get drum data
        drum_data = self.get_drum_data(
            door_height, track_radius, drum_model,
            high_lift_inches=high_lift_inches, low_headroom=low_headroom,
        )
        if drum_data is None:
            logger.warning(f"No drum found for height {door_height}\"")
            return None

        selected_drum, multiplier, turns = drum_data

        # Calculate IPPT and MIP
        ippt = self.calculate_ippt(multiplier, door_weight)
        mip_required = self.calculate_mip(ippt, turns, spring_qty)

        # Auto-select wire diameter if not specified
        if wire_diameter is None:
            wire_diameter = self._select_wire_for_mip(mip_required, coil_diameter, target_cycles)
            if wire_diameter is None:
                # Try larger coil diameters for heavy doors
                logger.info(f"MIP {mip_required:.1f} exceeds {coil_diameter}\" coil capacity, trying larger coils...")
                result = self._select_wire_and_coil_for_mip(mip_required, target_cycles, coil_diameter)
                if result is None:
                    logger.warning(f"No wire/coil combination found for MIP {mip_required:.1f} at {target_cycles} cycles")
                    return None
                wire_diameter, coil_diameter = result
                logger.info(f"Selected {wire_diameter}\" wire with {coil_diameter}\" coil for heavy door")

        # A Canimex size that is not itself a BC SKU (0.2375 → .234, 0.4305 →
        # .437) must be recalculated at the wire we actually sell. Keeping the
        # original length on the snapped SKU quotes the wrong rate.
        requested_wire = wire_diameter
        sold_wire = self.sale_engineering_wire(wire_diameter)
        snapped = abs(sold_wire - requested_wire) > 1e-9
        if snapped:
            logger.info(
                f"Spring wire {requested_wire}\" snaps to sold wire {sold_wire}\" — "
                f"recomputing length, IPPT and cycles"
            )
            wire_diameter = sold_wire

        # IPPT is a door property; restated after a snap so length and the
        # sold wire are one calculation.
        ippt = self.calculate_ippt(multiplier, door_weight)
        mip_required = self.calculate_mip(ippt, turns, spring_qty)

        def _geometry(wire):
            divider = self.get_divider(wire, coil_diameter)
            if divider is None:
                return None
            active = self.calculate_active_coils(spring_qty, divider, ippt)
            dead = self.get_dead_coil_factor(wire, coil_diameter)
            length = self.calculate_spring_length(active, dead)
            achieved = self.achieved_cycle_life(wire, mip_required)
            capacity = self.get_mip_capacity(wire, target_cycles)
            return divider, active, dead, length, achieved, capacity

        built = _geometry(wire_diameter)
        if built is None:
            logger.warning(f"No divider for {wire_diameter}\" wire at {coil_diameter}\" coil")
            return None
        divider, active_coils, dead_coil_factor, length, achieved, capacity = built

        # A snap onto a weaker SKU that cannot carry the target MIP is not
        # sold at the old length. Step up to the next sold wire and recompute.
        if snapped and (capacity is None or capacity < mip_required):
            try:
                from app.services.bc_part_number_mapper import get_bc_mapper
                bc_wires = sorted(get_bc_mapper().WIRE_SIZE_CODES)
            except Exception:
                bc_wires = []
            upgraded = None
            for bc_wire in bc_wires:
                if bc_wire <= wire_diameter + 1e-9:
                    continue
                candidate = self.sale_engineering_wire(bc_wire)
                if abs(candidate - wire_diameter) < 1e-9:
                    continue
                trial = _geometry(candidate)
                if trial is None:
                    continue
                if trial[5] is not None and trial[5] >= mip_required:
                    wire_diameter = candidate
                    divider, active_coils, dead_coil_factor, length, achieved, capacity = trial
                    upgraded = candidate
                    break
            if upgraded is None:
                logger.info(
                    f"Sold wire after snapping {requested_wire}\" cannot make "
                    f"{target_cycles} cycles at MIP {mip_required:.1f}"
                )
                return None
            logger.info(
                f"Snap of {requested_wire}\" stepped up to {wire_diameter}\" "
                f"and length was recomputed"
            )

        estimated_cycles, corrected_stress = self.estimated_cycle_life(
            wire_diameter, coil_diameter, mip_required,
        )
        return SpringResult(
            wire_diameter=wire_diameter,
            coil_diameter=coil_diameter,
            length=round(length, 2),
            active_coils=round(active_coils, 2),
            dead_coil_factor=dead_coil_factor,
            ippt=round(ippt, 2),
            mip_per_spring=round(mip_required, 2),
            turns=turns,
            spring_quantity=spring_qty,
            cycle_life=target_cycles,
            drum_model=selected_drum,
            multiplier=multiplier,
            achieved_cycles=achieved,
            estimated_cycles=estimated_cycles,
            corrected_stress_psi=round(corrected_stress) if corrected_stress else 0.0,
        )

    def calculate_spring_options(
        self,
        door_weight: float,
        door_height: int,
        track_radius: int = 15,
        spring_qty: int = 2,
        target_cycles: int = 10000,
        drum_model: str = None,
        high_lift_inches: int = 0,
        low_headroom: bool = False,
    ) -> SpringOptions:
        """
        Calculate multiple spring options for a door configuration.

        Returns multiple wire/coil combinations that work for the door,
        sorted by spring length (shortest first).
        """
        # Get drum data
        drum_data = self.get_drum_data(
            door_height, track_radius, drum_model,
            high_lift_inches=high_lift_inches, low_headroom=low_headroom,
        )
        if drum_data is None:
            return SpringOptions(
                door_weight=door_weight,
                door_height=door_height,
                track_radius=track_radius,
                spring_quantity=spring_qty,
                target_cycles=target_cycles,
                drum_model="NONE",
                ippt=0,
                mip_required=0,
                options=[],
                warnings=[f"No drum found for height {door_height}\""]
            )

        selected_drum, multiplier, turns = drum_data
        ippt = self.calculate_ippt(multiplier, door_weight)
        mip_required = self.calculate_mip(ippt, turns, spring_qty)

        options = []
        warnings = []

        # Stocked IDs only. 1-3/4" is not carried.
        coil_diameters = list(SOLD_COIL_IDS)

        for coil_diam in coil_diameters:
            # Find wire diameters that work with this coil
            for wire_diam in sorted(self.dividers.keys()):
                if coil_diam not in self.dividers.get(wire_diam, {}):
                    continue

                # Check MIP capacity
                mip_capacity = self.get_mip_capacity(wire_diam, target_cycles)
                if mip_capacity is None or mip_capacity < mip_required:
                    continue

                # Calculate spring
                result = self.calculate_spring(
                    door_weight=door_weight,
                    door_height=door_height,
                    track_radius=track_radius,
                    spring_qty=spring_qty,
                    wire_diameter=wire_diam,
                    coil_diameter=coil_diam,
                    target_cycles=target_cycles,
                    drum_model=selected_drum,
                    high_lift_inches=high_lift_inches,
                    low_headroom=low_headroom,
                )

                if result:
                    options.append(result)

        # Closest cycle life, then least steel. Length is not the objective.
        options.sort(key=lambda x: (
            abs((x.achieved_cycles or x.cycle_life) - target_cycles),
            1 if any(abs(x.wire_diameter - t) <= 0.004 for t in WIRE_393_TARGETS) else 0,
            x.weight * x.spring_quantity,
            x.wire_diameter,
            x.length,
        ))

        # Select recommended option (shortest spring that fits common dimensions)
        recommended = None
        for opt in options:
            # Prefer springs under 36" for ease of handling
            if opt.length <= 36:
                recommended = opt
                break

        if recommended is None and options:
            recommended = options[0]

        return SpringOptions(
            door_weight=door_weight,
            door_height=door_height,
            track_radius=track_radius,
            spring_quantity=spring_qty,
            target_cycles=target_cycles,
            drum_model=selected_drum,
            ippt=round(ippt, 2),
            mip_required=round(mip_required, 2),
            options=options,
            recommended=recommended,
            warnings=warnings
        )

    def _select_wire_for_mip(
        self,
        mip_required: float,
        coil_diameter: float,
        target_cycles: int
    ) -> Optional[float]:
        """Select smallest wire diameter that can handle required MIP."""
        for wire_diam in sorted(self.mip_capacity.keys()):
            # Check if wire/coil combination exists
            if coil_diameter not in self.dividers.get(wire_diam, {}):
                continue

            # Check MIP capacity
            mip_capacity = self.get_mip_capacity(wire_diam, target_cycles)
            if mip_capacity and mip_capacity >= mip_required:
                return wire_diam

        return None

    def _select_wire_and_coil_for_mip(
        self,
        mip_required: float,
        target_cycles: int,
        preferred_coil: float = 2.0
    ) -> Optional[Tuple[float, float]]:
        """
        Select wire diameter and coil diameter that can handle required MIP.

        For heavy doors, the standard 2" coil may not work, so we try
        progressively larger coil diameters.

        Returns: (wire_diameter, coil_diameter) or None
        """
        # Stocked IDs only. 1-3/4" is not carried; a request for it starts at 2".
        # Canimex's table includes 2.5, 4.5, 5.25, 5.875, 7.625 — none of
        # those are stocked, so picks at those IDs would never resolve to a
        # real BC SKU. Heavier configs that don't fit on a 6" coil should
        # escalate to duplex or fail to a manual SP-CUSTOM line.
        coil_diameters_to_try = [sold_coil(preferred_coil), 2.0, 2.625, 3.75, 6.0]
        # Remove duplicates while preserving order
        seen = set()
        coil_diameters_to_try = [x for x in coil_diameters_to_try if not (x in seen or seen.add(x))]

        for coil_diam in coil_diameters_to_try:
            for wire_diam in sorted(self.mip_capacity.keys()):
                # Check if wire/coil combination exists in dividers
                if coil_diam not in self.dividers.get(wire_diam, {}):
                    continue

                # Check MIP capacity
                mip_capacity = self.get_mip_capacity(wire_diam, target_cycles)
                if mip_capacity and mip_capacity >= mip_required:
                    return (wire_diam, coil_diam)

        return None


    def calculate_conversion(
        self,
        current_wire: float,
        current_coil: float,
        current_length: float,
        current_spring_qty: int = 1,
        replacement_spring_qty: int = 1,
        replacement_coil: float = None,
        replacement_wire: float = None,
        target_cycles: int = 10000,
    ) -> Dict[str, Any]:
        """
        Convert current spring specs to replacement spring specs.

        Given an existing spring (wire, coil, length), reverse-engineers the IPPT
        then calculates what a replacement spring would look like with potentially
        different quantity, coil size, or wire size.

        Returns both current and replacement spring analysis.
        """
        # Existing-spring (conversion) mode honours the requested cycle life.
        # The old path always rated max turns off the 10,000-cycle MIP column.
        if target_cycles < 10000:
            target_cycles = 10000
        if target_cycles not in STANDARD_CYCLE_LIVES:
            target_cycles = min(STANDARD_CYCLE_LIVES, key=lambda c: abs(c - target_cycles))

        # Normalize wire to closest Canimex value
        norm_wire = normalize_wire_diameter(current_wire)
        # 1-3/4" is not sold. Keep the entered spring for the IPPT reverse
        # calculation, and build the replacement on 2" unless a stocked
        # replacement ID was requested.
        coil_note = None
        if is_unsold_coil(current_coil) or is_unsold_coil(replacement_coil):
            if replacement_coil is None or is_unsold_coil(replacement_coil):
                replacement_coil = 2.0
                if not replacement_wire and self.get_divider(norm_wire, 2.0) is not None:
                    replacement_wire = norm_wire
                elif not replacement_wire:
                    wires = [w for w, table in self.dividers.items() if 2.0 in table]
                    replacement_wire = min(wires, key=lambda w: abs(w - norm_wire))
            coil_note = COIL_CONVERSION_NOTE

        # Get divider for current spring
        divider = self.get_divider(norm_wire, current_coil)
        if divider is None:
            return {"success": False, "error": f"No data for {current_wire}\" wire at {current_coil}\" coil"}

        # Get dead coil factor for current spring
        dcf = self.get_dead_coil_factor(norm_wire, current_coil)

        # Reverse-calculate active coils from length
        active_coils = current_length - dcf
        if active_coils <= 0:
            return {"success": False, "error": "Spring length is too short for this wire/coil combination"}

        # Reverse-calculate IPPT: active_coils = (qty × divider) / IPPT  =>  IPPT = (qty × divider) / active_coils
        ippt = (current_spring_qty * divider) / active_coils

        # Get MIP and max turns for current spring from MIP table
        current_mip_10k = self.get_mip_capacity(norm_wire, 10000)
        current_mip_15k = self.get_mip_capacity(norm_wire, 15000)
        current_mip_25k = self.get_mip_capacity(norm_wire, 25000)
        current_mip_target = self.get_mip_capacity(norm_wire, target_cycles)

        # Estimate max turns at the REQUESTED cycle life, not always 10k.
        current_max_turns = None
        if current_mip_target and ippt > 0:
            current_max_turns = round((current_mip_target * current_spring_qty) / ippt, 1)

        # Current spring weight
        current_weight = calculate_spring_weight(norm_wire, current_coil, current_length)

        # Build current spring analysis
        current_analysis = {
            "wire_diameter": norm_wire,
            "coil_diameter": current_coil,
            "length": current_length,
            "active_coils": round(active_coils, 2),
            "ippt": round(ippt, 2),
            "spring_quantity": current_spring_qty,
            "max_turns": current_max_turns,
            "weight": current_weight,
            "mip_capacity": {
                "10k": current_mip_10k,
                "15k": current_mip_15k,
                "25k": current_mip_25k,
                "target": current_mip_target,
            },
            "target_cycles": target_cycles,
        }

        # Calculate replacement spring
        repl_coil = replacement_coil if replacement_coil else current_coil
        replacement = None

        if replacement_wire:
            # Specific wire requested - calculate length for that wire
            norm_repl_wire = normalize_wire_diameter(replacement_wire)
            repl_divider = self.get_divider(norm_repl_wire, repl_coil)
            if repl_divider:
                repl_active = (replacement_spring_qty * repl_divider) / ippt
                repl_dcf = self.get_dead_coil_factor(norm_repl_wire, repl_coil)
                repl_length = repl_active + repl_dcf
                repl_weight = calculate_spring_weight(norm_repl_wire, repl_coil, repl_length)
                repl_mip_10k = self.get_mip_capacity(norm_repl_wire, 10000)
                repl_mip_15k = self.get_mip_capacity(norm_repl_wire, 15000)
                repl_mip_25k = self.get_mip_capacity(norm_repl_wire, 25000)
                repl_mip_target = self.get_mip_capacity(norm_repl_wire, target_cycles)
                repl_max_turns = None
                if repl_mip_target and ippt > 0:
                    repl_max_turns = round((repl_mip_target * replacement_spring_qty) / ippt, 1)

                replacement = {
                    "wire_diameter": norm_repl_wire,
                    "coil_diameter": repl_coil,
                    "length": round(repl_length, 2),
                    "active_coils": round(repl_active, 2),
                    "ippt": round(ippt, 2),
                    "spring_quantity": replacement_spring_qty,
                    "max_turns": repl_max_turns,
                    "weight": repl_weight,
                    "mip_capacity": {
                        "10k": repl_mip_10k,
                        "15k": repl_mip_15k,
                        "25k": repl_mip_25k,
                        "target": repl_mip_target,
                    },
                    "target_cycles": target_cycles,
                }
        else:
            # Auto-select: find all viable wire sizes for the replacement coil
            # Return the one closest in length to the current spring
            candidates = []
            for wire_diam in sorted(self.dividers.keys()):
                if repl_coil not in self.dividers.get(wire_diam, {}):
                    continue
                repl_divider = self.dividers[wire_diam][repl_coil]
                repl_active = (replacement_spring_qty * repl_divider) / ippt
                repl_dcf = self.get_dead_coil_factor(wire_diam, repl_coil)
                repl_length = repl_active + repl_dcf
                repl_weight = calculate_spring_weight(wire_diam, repl_coil, repl_length)
                repl_mip_10k = self.get_mip_capacity(wire_diam, 10000)
                repl_mip_15k = self.get_mip_capacity(wire_diam, 15000)
                repl_mip_25k = self.get_mip_capacity(wire_diam, 25000)
                repl_mip_target = self.get_mip_capacity(wire_diam, target_cycles)
                # A replacement that cannot make the requested cycle life is
                # not a candidate. Honour cycleLife even in existing-spring mode.
                if not repl_mip_target:
                    continue
                # The door's turns do not change with the spring. The
                # replacement must carry the turns the measured spring was
                # rated for (its 10k MIP) at the requested cycle life, or it
                # is a 0-cycle spring that only looks cheaper.
                if (
                    current_mip_10k
                    and repl_mip_target * replacement_spring_qty + 1e-6
                    < current_mip_10k * current_spring_qty
                ):
                    continue
                repl_max_turns = None
                if ippt > 0:
                    repl_max_turns = round((repl_mip_target * replacement_spring_qty) / ippt, 1)

                candidates.append({
                    "wire_diameter": wire_diam,
                    "coil_diameter": repl_coil,
                    "length": round(repl_length, 2),
                    "active_coils": round(repl_active, 2),
                    "ippt": round(ippt, 2),
                    "spring_quantity": replacement_spring_qty,
                    "max_turns": repl_max_turns,
                    "weight": repl_weight,
                    "mip_capacity": {
                        "10k": repl_mip_10k,
                        "15k": repl_mip_15k,
                        "25k": repl_mip_25k,
                        "target": repl_mip_target,
                    },
                    "target_cycles": target_cycles,
                    "wire_lb": repl_weight,
                })

            if candidates:
                # Same order as a new door: closest life, .393 last, then the
                # portal price of the set. Steel weight is only a later tiebreak.
                from app.services.spring_pricing import portal_replacement_cost

                def _conv_key(c):
                    rated = c["target_cycles"]
                    cost = portal_replacement_cost(
                        c["wire_diameter"], c["coil_diameter"], c["length"], c["spring_quantity"],
                    )
                    c["portal_price"] = cost
                    return (
                        abs(rated - target_cycles),
                        1 if any(abs(c["wire_diameter"] - t) <= 0.004 for t in WIRE_393_TARGETS) else 0,
                        0 if cost is not None else 1,
                        cost if cost is not None else 0,
                        c["weight"] * c["spring_quantity"],
                        c["wire_diameter"],
                        abs(c["length"] - current_length),
                    )
                replacement = min(candidates, key=_conv_key)

        # Calculate minimum door widths for different spring quantities
        min_door_widths = {}
        for qty in [1, 2, 3, 4]:
            # Rough estimate: 2 drums (10") + 2 end plates (5") + qty springs + qty winders + gaps
            repl = replacement or current_analysis
            spring_len = repl["length"]
            drum_total = 10.0
            end_plates = 5.0
            winder_per = 3.0
            gap = 0.25 * (4 + qty * 2)
            min_width = drum_total + end_plates + (qty * spring_len) + (qty * winder_per) + gap
            min_door_widths[qty] = round(min_width, 1)

        # Calculate duplex options (6" outer + 3.75" inner nested)
        duplex_options = self._calculate_duplex_conversions(
            ippt, current_spring_qty, target_cycles=target_cycles,
        )

        return {
            "success": True,
            "current": current_analysis,
            "replacement": replacement,
            "coil_conversion_note": coil_note,
            "all_candidates": candidates if not replacement_wire else None,
            "duplex_options": duplex_options,
            "min_door_widths": min_door_widths,
            "ippt": round(ippt, 2),
            "target_cycles": target_cycles,
        }

    def ssc_duplex_wires(
        self,
        position_mip: float,
        target_cycles: int,
        outer_wires,
        inner_wires,
    ) -> Optional[Tuple[float, float]]:
        """Pick a duplex nest's wires the way Service Spring's Spring
        Engineering does (calcDuplex): the outer carries 65% and the inner
        35% of the nest's MIP; each is the lightest stocked wire whose
        10k-cycle MIP covers its share divided by SSC's cycles factor.

        ``position_mip`` is the MIP of one nest (IPPT x turns / nests).
        Returns (outer, inner) from the given wire lists, or None.
        """
        factor = ssc_cycles_factor(target_cycles)
        need = position_mip / factor

        def _first(wires, share):
            for w in sorted(set(wires)):
                cap = SSC_MIP_10K.get(round(w, 4))
                if cap is not None and cap * (1 + SSC_MIP_ROUNDING_TOLERANCE) >= need * share:
                    return w
            return None

        ow = _first(outer_wires, SSC_DUPLEX_OUTER_SHARE)
        iw = _first(inner_wires, 1.0 - SSC_DUPLEX_OUTER_SHARE)
        if ow is None or iw is None:
            return None
        return ow, iw

    def duplex_nest(
        self,
        outer_wire: float,
        inner_wire: float,
        positions: int,
        ippt: float,
        outer_coil: float = 6.0,
        inner_coil: float = 3.75,
        cone_clearance: float = 1.0,
    ) -> Optional[dict]:
        """Size one duplex nest (outer + inner wound together) the SSC way.

        Each shaft position is ONE nest. The door's IPPT is shared by the
        positions, and inside a nest the outer and inner add their rates:

            outer_div / N_outer + inner_div / N_inner = IPPT / positions

        with the inner built ``cone_clearance`` inches shorter than the
        outer (inner length = outer length - 1"). Service Spring's Spring
        Engineering gives exactly that 1" step (28x20 HL72 D800-120,
        1900.9 lb, 6 springs: .3625 x 6 x 38.25 / .2955 x 3.75 x 37.25).

        Torque splits by rate, so each spring is checked against its own
        share of the position MIP (no 2/3 + 1/2 rule).

        Returns lengths, active coils and torque shares, or None.
        """
        if ippt <= 0 or positions <= 0:
            return None
        do = self.get_divider(outer_wire, outer_coil)
        di = self.get_divider(inner_wire, inner_coil)
        if not do or not di:
            return None
        fo = self.get_dead_coil_factor(outer_wire, outer_coil)
        fi = self.get_dead_coil_factor(inner_wire, inner_coil)
        target_rate = ippt / positions
        offset = fo - cone_clearance - fi  # N_inner = N_outer + offset

        def rate(n_outer):
            n_inner = n_outer + offset
            if n_inner <= 0:
                return float("inf")
            return do / n_outer + di / n_inner

        lo = max(0.5, -offset + 0.01)
        hi = 2000.0
        if rate(hi) > target_rate:
            return None
        for _ in range(80):
            mid = (lo + hi) / 2
            if rate(mid) > target_rate:
                lo = mid
            else:
                hi = mid
        n_outer = hi
        n_inner = n_outer + offset
        r_outer = do / n_outer
        r_inner = di / n_inner
        share_outer = r_outer / (r_outer + r_inner)
        return {
            "outer_length": round(n_outer + fo, 2),
            "inner_length": round(n_inner + fi, 2),
            "outer_active": n_outer,
            "inner_active": n_inner,
            "outer_share": share_outer,
            "inner_share": 1.0 - share_outer,
            "combined_divider": do + di,
        }

    def _calculate_duplex_conversions(
        self,
        ippt: float,
        spring_qty: int = 2,
        outer_coil: float = 6.0,
        inner_coil: float = 3.75,
        target_cycles: int = 10000,
    ) -> list[dict]:
        """Calculate duplex spring options for a given IPPT.

        Duplex springs nest a smaller coil inside a larger one.
        Both contribute torque, allowing much shorter springs.
        Standard combo: 6" outer + 3-3/4" inner.

        Returns list of viable options sorted by outer spring length (shortest first).
        """
        options = []

        for outer_wire in sorted(self.dividers.keys()):
            outer_div = self.get_divider(outer_wire, outer_coil)
            if not outer_div:
                continue

            for inner_wire in sorted(self.dividers.keys()):
                if inner_wire >= outer_wire:
                    continue  # Inner must be smaller wire
                inner_div = self.get_divider(inner_wire, inner_coil)
                if not inner_div:
                    continue

                # Combined divider per duplex position
                combined_divider = outer_div + inner_div

                # Same nest sizing as the door calculator (duplex_nest):
                # rates add per position, inner built 1" shorter than outer.
                nest = self.duplex_nest(
                    outer_wire, inner_wire, spring_qty, ippt,
                    outer_coil=outer_coil, inner_coil=inner_coil,
                )
                if nest is None:
                    continue
                outer_length = round(nest["outer_length"], 1)
                inner_length = round(nest["inner_length"], 1)

                # Filter impractical results
                if outer_length < 8 or outer_length > 48:
                    continue
                if inner_length < 6 or inner_length > 45:
                    continue

                # Both wires need a chart rating at the requested cycle life.
                # Which one fatigues first is checked on a real door, where
                # each carries its rate share of the position MIP.
                outer_mip_target = self.get_mip_capacity(outer_wire, target_cycles)
                inner_mip_target = self.get_mip_capacity(inner_wire, target_cycles)
                if not outer_mip_target or not inner_mip_target:
                    continue
                outer_mip_10k = self.get_mip_capacity(outer_wire, 10000)
                inner_mip_10k = self.get_mip_capacity(inner_wire, 10000)
                outer_mip_25k = self.get_mip_capacity(outer_wire, 25000)
                inner_mip_25k = self.get_mip_capacity(inner_wire, 25000)

                # Spring weights
                outer_weight = calculate_spring_weight(outer_wire, outer_coil, outer_length)
                inner_weight = calculate_spring_weight(inner_wire, inner_coil, inner_length)
                wire_lb = round(((outer_weight or 0) + (inner_weight or 0)) * spring_qty, 2)

                options.append({
                    "outer": {
                        "wire_diameter": outer_wire,
                        "coil_diameter": outer_coil,
                        "length": outer_length,
                        "mip_10k": outer_mip_10k,
                        "mip_25k": outer_mip_25k,
                        "mip_target": outer_mip_target,
                        "weight": outer_weight,
                    },
                    "inner": {
                        "wire_diameter": inner_wire,
                        "coil_diameter": inner_coil,
                        "length": inner_length,
                        "mip_10k": inner_mip_10k,
                        "mip_25k": inner_mip_25k,
                        "mip_target": inner_mip_target,
                        "weight": inner_weight,
                    },
                    "combined_divider": round(combined_divider, 1),
                    "spring_quantity": spring_qty,
                    "total_weight": round((outer_weight or 0) + (inner_weight or 0), 2),
                    "ippt": round(ippt, 2),
                    "turns": None,
                    "cycles": target_cycles,
                    "wire_lb": wire_lb,
                })

        # Closest (all are at the requested life), .393 last, then portal
        # price. An unpriced wire sorts after priced options. Steel is later.
        from app.services.spring_pricing import portal_replacement_cost

        def _duplex_key(o):
            cost = portal_replacement_cost(
                o["outer"]["wire_diameter"], o["outer"]["coil_diameter"], o["outer"]["length"],
                o["spring_quantity"],
                is_duplex=True,
                inner_wire_diameter=o["inner"]["wire_diameter"],
                inner_coil_diameter=o["inner"]["coil_diameter"],
                inner_length=o["inner"]["length"],
                duplex_pairs=o["spring_quantity"],
            )
            o["portal_price"] = cost
            return (
                1 if any(abs(o["outer"]["wire_diameter"] - t) <= 0.004 for t in WIRE_393_TARGETS) else 0,
                0 if cost is not None else 1,
                cost if cost is not None else 0,
                o["wire_lb"],
                o["outer"]["wire_diameter"],
                o["outer"]["length"],
            )
        options.sort(key=_duplex_key)
        return options[:3]


# Global instance
spring_calculator = SpringCalculatorService()


def normalize_wire_diameter(wire: float) -> float:
    """
    Normalize a wire diameter to the nearest Canimex engineering value.

    BC inventory and part numbers use rounded wire sizes (e.g. 0.272, 0.293, 0.348)
    while Canimex tables use precise values (0.2730, 0.2950, 0.3437). This function
    maps any input wire to the closest Canimex value within tolerance.

    Returns the original value if no close match is found.
    """
    if wire in CANIMEX_DIVIDERS:
        return wire
    closest = min(CANIMEX_DIVIDERS.keys(), key=lambda w: abs(w - wire))
    if abs(closest - wire) <= 0.005:
        return closest
    return wire


# ============================================================================
# HELPER FUNCTIONS
# ============================================================================

def calculate_spring_for_door(
    door_weight: float,
    door_height: int,
    track_radius: int = 15,
    spring_qty: int = 2,
    target_cycles: int = 10000
) -> Optional[Dict[str, Any]]:
    """
    Calculate spring specifications for a door.

    Convenience function that returns a dictionary for API responses.
    """
    result = spring_calculator.calculate_spring(
        door_weight=door_weight,
        door_height=door_height,
        track_radius=track_radius,
        spring_qty=spring_qty,
        target_cycles=target_cycles
    )

    if result is None:
        return None

    return {
        "wire_diameter": result.wire_diameter,
        "coil_diameter": result.coil_diameter,
        "length": result.length,
        "active_coils": result.active_coils,
        "dead_coil_factor": result.dead_coil_factor,
        "ippt": result.ippt,
        "mip_per_spring": result.mip_per_spring,
        "turns": result.turns,
        "spring_quantity": result.spring_quantity,
        "cycle_life": result.cycle_life,
        "drum_model": result.drum_model,
        "multiplier": result.multiplier,
        "weight": result.weight,
        "part_number": result.part_number
    }


def get_spring_options_for_door(
    door_weight: float,
    door_height: int,
    track_radius: int = 15,
    spring_qty: int = 2,
    target_cycles: int = 10000
) -> Dict[str, Any]:
    """
    Get multiple spring options for a door.

    Returns all viable wire/coil combinations sorted by length.
    """
    options = spring_calculator.calculate_spring_options(
        door_weight=door_weight,
        door_height=door_height,
        track_radius=track_radius,
        spring_qty=spring_qty,
        target_cycles=target_cycles
    )

    return {
        "door_weight": options.door_weight,
        "door_height": options.door_height,
        "track_radius": options.track_radius,
        "spring_quantity": options.spring_quantity,
        "target_cycles": options.target_cycles,
        "drum_model": options.drum_model,
        "ippt": options.ippt,
        "mip_required": options.mip_required,
        "options": [
            {
                "wire_diameter": opt.wire_diameter,
                "coil_diameter": opt.coil_diameter,
                "length": opt.length,
                "part_number": opt.part_number
            }
            for opt in options.options
        ],
        "recommended": {
            "wire_diameter": options.recommended.wire_diameter,
            "coil_diameter": options.recommended.coil_diameter,
            "length": options.recommended.length,
            "part_number": options.recommended.part_number
        } if options.recommended else None,
        "warnings": options.warnings
    }
