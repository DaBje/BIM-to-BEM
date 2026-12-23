# BIM-to-BEM.py
#
# Table of contents - jump with Ctrl+Shift+O (Go to Symbol) or search for "#  1 ".
#
#   1  CONSTANTS AND DATA     tables and fixed values, no logic
#   2  PURE CALCULATIONS      maths only: no bpy, no IFC entities
#   3  IFC READING / WRITING  IfcOpenShell / Bonsai access, no Blender UI
#   4  BEM READINESS CHECK    exporter requirements and checks (milestone 1)
#   5  ENERGYPLUS             epJSON writer and simulation run (milestone 4)
#   6  BLENDER                scene properties, viewport, operators, panels, registration
#
# Rule: a section may only use the sections above it, never the ones below.
# Section 6 is the only place that touches bpy, the scene or the UI.

bl_info = {
    "name": "BIM to BEM",
    "author": "DaBje",
    "version": (3, 1, 1),
    "blender": (5, 2, 1),
    # Tested with Bonsai 0.9.0
    "location": "View3D > Sidebar (N) > BIM to BEM",
    "description": "Query net floor area, volume, OWR and WFR (opening-to-floor ratio per DIN 4108-2) of IFC spaces with orientation breakdown.",
    "category": "Object",
}

import math
import bpy
from bpy.types import PropertyGroup, UIList, Panel, Operator
from bpy.props import (
    StringProperty,
    FloatProperty,
    IntProperty,
    BoolProperty,
    CollectionProperty,
    EnumProperty,
)


# =========================================================================== #
#  1  CONSTANTS AND DATA
#  Tables and fixed values only - no logic.
# =========================================================================== #


# --------------------------------------------------------------------------- #
# U-value constants (ISO 6946) and IFC property locations
# --------------------------------------------------------------------------- #

_UVAL_R_SI = 0.13   # m²K/W — internal surface resistance (ISO 6946)
_UVAL_R_SE = 0.04   # m²K/W — external surface resistance

_UVAL_PSET = {
    "Wall":   ("Pset_WallCommon",   "ThermalTransmittance"),
    "Window": ("Pset_WindowCommon", "ThermalTransmittance"),
    "Door":   ("Pset_DoorCommon",   "ThermalTransmittance"),
    "Roof":   ("Pset_SlabCommon",   "ThermalTransmittance"),
    "Floor":  ("Pset_SlabCommon",   "ThermalTransmittance"),
}


# --------------------------------------------------------------------------- #
# Orientation
# --------------------------------------------------------------------------- #

CARDINALS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")

# Solar-gain weights per cardinal (northern hemisphere, 8-direction).
# S = most direct sun → 1.0; N = almost none → 0.2.
# Diagonal directions interpolated between their neighbours.
# Criticality = Σ(opening_area × weight) / total_floor_area.
ORIENT_WEIGHTS = {
    "N":  0.2, "NE": 0.4,
    "E":  0.6, "SE": 0.8,
    "S":  1.0, "SW": 0.8,
    "W":  0.6, "NW": 0.4,
}


# --------------------------------------------------------------------------- #
# DIN 4108-2 tables
# --------------------------------------------------------------------------- #

# S1 table: (nutzung, nachtlueftung, bauart) -> (A, B, C)
_S1 = {
    'wohn': {
        'ohne':   {'leicht': (0.071, 0.056, 0.041),
                   'mittel': (0.080, 0.067, 0.054),
                   'schwer': (0.087, 0.074, 0.061)},
        'erhoht': {'leicht': (0.098, 0.088, 0.078),
                   'mittel': (0.114, 0.103, 0.092),
                   'schwer': (0.125, 0.113, 0.101)},
        'hoch':   {'leicht': (0.128, 0.117, 0.105),
                   'mittel': (0.160, 0.152, 0.143),
                   'schwer': (0.181, 0.171, 0.160)},
    },
    'nichtwohn': {
        'ohne':   {'leicht': (0.013, 0.007, 0.000),
                   'mittel': (0.020, 0.013, 0.006),
                   'schwer': (0.025, 0.018, 0.011)},
        'erhoht': {'leicht': (0.071, 0.060, 0.048),
                   'mittel': (0.089, 0.081, 0.072),
                   'schwer': (0.101, 0.092, 0.083)},
        'hoch':   {'leicht': (0.090, 0.082, 0.074),
                   'mittel': (0.135, 0.124, 0.113),
                   'schwer': (0.170, 0.158, 0.145)},
    },
}
_KLIMA_IDX = {'A': 0, 'B': 1, 'C': 2}

# S2 parameters: nutzung -> (a, b)  where S2 = a - b * f_WG
_S2_PARAMS = {'wohn': (0.060, 0.231), 'nichtwohn': (0.030, 0.115)}

# S6: bauart -> value when passive cooling is active
_S6_VALS = {'leicht': 0.02, 'mittel': 0.04, 'schwer': 0.06}

# F_C table (DIN 4108-2 Tab. 7): sonnenschutz_type -> (g≤0.40, g>0.40 dreifach, g>0.40 zweifach)
_FC_TABLE = {
    'none':  (1.00, 1.00, 1.00),  # ohne Sonnenschutzvorrichtung
    '2_1':   (0.65, 0.70, 0.65),  # innen: weiß / hoch reflektierend, geringe Transparenz
    '2_2':   (0.75, 0.80, 0.75),  # innen: helle Farben / geringe Transparenz
    '2_3':   (0.90, 0.90, 0.85),  # innen: dunkle Farben / höhere Transparenz
    '3_1_1': (0.40, 0.35, 0.35),  # außen: Fensterläden / Rollläden ¾ geschlossen
    '3_1_2': (0.15, 0.10, 0.10),  # außen: Fensterläden / Rollläden geschlossen
    '3_2_1': (0.30, 0.25, 0.25),  # außen: Jalousie/Raffstore 45° Lamellenstellung
    '3_2_2': (0.20, 0.15, 0.15),  # außen: Jalousie/Raffstore 10° Lamellenstellung
    '3_3':   (0.30, 0.25, 0.25),  # außen: Markise, parallel zur Verglasung
    '3_4':   (0.55, 0.50, 0.50),  # außen: Vordächer / Markisen allgemein
}


# --------------------------------------------------------------------------- #
# Colour maps
# --------------------------------------------------------------------------- #

# 11 control points sampled from the viridis colormap (t = 0..1)
_VIRIDIS = [
    (0.267, 0.005, 0.329),   # t=0.0  dark purple  <- highest WFR (most critical)
    (0.282, 0.100, 0.422),   # t=0.1
    (0.263, 0.196, 0.492),   # t=0.2
    (0.220, 0.292, 0.532),   # t=0.3
    (0.177, 0.390, 0.553),   # t=0.4
    (0.139, 0.488, 0.551),   # t=0.5
    (0.128, 0.587, 0.526),   # t=0.6
    (0.219, 0.682, 0.471),   # t=0.7
    (0.399, 0.763, 0.367),   # t=0.8
    (0.620, 0.826, 0.226),   # t=0.9
    (0.993, 0.906, 0.144),   # t=1.0  bright yellow <- lowest non-zero WFR
]


# Distinct colors for the heating-condition colorize mode.
_COLOR_HEATED     = (0.90, 0.42, 0.05)   # warm orange
_COLOR_LOW_HEATED = (0.80, 0.70, 0.10)   # amber yellow
_COLOR_UNHEATED   = (0.15, 0.50, 0.85)   # cool blue

# Per-zone color palettes per condition category.
_WARM_ZONE_COLORS = [
    (0.90, 0.42, 0.05),
    (0.85, 0.20, 0.15),
    (0.95, 0.70, 0.10),
    (0.80, 0.55, 0.15),
    (0.70, 0.30, 0.05),
    (0.95, 0.45, 0.35),
    (0.75, 0.15, 0.30),
    (0.90, 0.60, 0.20),
]
_LOW_ZONE_COLORS = [
    (0.80, 0.70, 0.10),
    (0.75, 0.62, 0.08),
    (0.85, 0.75, 0.15),
    (0.70, 0.58, 0.12),
]
# BEM readiness colours: worst finding per element, "ok" = checked and complete.
_READINESS_COLORS = {
    "error":   (0.85, 0.15, 0.15),   # red
    "warning": (0.95, 0.60, 0.10),   # orange
    "info":    (0.25, 0.55, 0.90),   # blue
    "ok":      (0.25, 0.70, 0.30),   # green
}
# EnergyPlus surface preview, by boundary condition / opening type.
_BEM_SURFACE_COLORS = {
    "Outdoors":  (0.20, 0.45, 0.85),   # blue
    "Ground":    (0.55, 0.35, 0.15),   # brown
    "Adiabatic": (0.75, 0.75, 0.75),   # light grey
    "Window":    (0.35, 0.85, 0.95),   # cyan
    "Door":      (0.30, 0.20, 0.10),   # dark brown
    "GlassDoor": (0.35, 0.85, 0.95),   # cyan, like windows
}
_BEM_PREVIEW_COLL = "BEM Surfaces"
# Missing-data ramp: 1 missing item -> yellow, most missing -> red.
_COUNT_RAMP = ((0.95, 0.85, 0.20), (0.85, 0.15, 0.15))
_COOL_ZONE_COLORS = [
    (0.15, 0.50, 0.85),
    (0.10, 0.65, 0.75),
    (0.20, 0.35, 0.80),
    (0.05, 0.55, 0.55),
    (0.30, 0.60, 0.90),
    (0.15, 0.45, 0.65),
    (0.25, 0.75, 0.85),
    (0.10, 0.30, 0.70),
]


# --------------------------------------------------------------------------- #
# Tags and names written by the add-on
# --------------------------------------------------------------------------- #

_BEM_ZONE_TAG = "BIM_to_BEM_auto_zone"
_BEM_ZONE_COLL = "BEM Zones"

# Property set recording every value the add-on filled into the IFC:
#   property "<Pset name>.<Property name>" = source ("user", "default", "library: <entry>")
_SOURCE_PSET = "BIMtoBEM_DataSource"


# --------------------------------------------------------------------------- #
# Fill-in fields (milestone 2)
# --------------------------------------------------------------------------- #
# field: (label, unit, property set, property, plausible min, plausible max)
# The property set of "u" depends on the element class (see _u_pset_name).

_FILL_FIELDS = {
    "lambda":        ("λ", "W/(m·K)",  "Pset_MaterialThermal",       "ThermalConductivity",        0.001, 500.0),
    "density":       ("ρ", "kg/m³",    "Pset_MaterialCommon",        "MassDensity",                1.0,   25000.0),
    "heat_capacity": ("c", "J/(kg·K)", "Pset_MaterialThermal",       "SpecificHeatCapacity",       50.0,  10000.0),
    "u":             ("U", "W/(m²·K)", None,                         "ThermalTransmittance",       0.05,  10.0),
    "g":             ("g", "–",        "Pset_DoorWindowGlazingType", "SolarHeatGainTransmittance", 0.01,  1.0),
}
_MATERIAL_FIELDS = ("lambda", "density", "heat_capacity")


# --------------------------------------------------------------------------- #
# Data libraries (built-in defaults)
# --------------------------------------------------------------------------- #
# Built-in entries live here; the user's editable JSON file in Blender's user
# folder adds to them or overrides them by name (see _load_library, section 6).
#   materials:      name -> {"lambda": W/(m·K), "density": kg/m³,
#                            "heat_capacity": J/(kg·K), "keywords": [...],
#                            "typical": True, "source": "..."}
#   usage_profiles: defined in milestone 3
# The built-in materials are typical textbook values for early-stage BEM, not
# copied from a standard's tables.  They are marked "typical" in the IFC so they
# can be told apart and replaced by DIN 4108-4 / EN ISO 10456 / product data.
# Keywords are matched against the IFC material name (longest match wins).

_TYPICAL = "typical value for early design - verify against DIN 4108-4 / EN ISO 10456 or product data"


def _typical(lam, rho, c, *keywords):
    return {"lambda": lam, "density": rho, "heat_capacity": c,
            "keywords": list(keywords), "typical": True, "source": _TYPICAL}


_DEFAULT_LIBRARIES = {
    "materials": {
        "Stahlbeton":                 _typical(2.5,   2400, 1000, "stahlbeton", "reinforced concrete"),
        "Beton":                      _typical(2.0,   2400, 1000, "beton", "concrete"),
        "Leichtbeton":                _typical(0.8,   1400, 1000, "leichtbeton", "lightweight concrete"),
        "Porenbeton":                 _typical(0.12,   400, 1000, "porenbeton", "gasbeton",
                                               "aerated concrete"),
        "Kalksandstein":              _typical(0.99,  1800, 1000, "kalksandstein", "calcium silicate"),
        "Vollziegel":                 _typical(0.81,  1800, 1000, "vollziegel", "klinker", "solid brick"),
        "Zementestrich":              _typical(1.4,   2000, 1000, "estrich", "screed"),
        "Kalkzementputz":             _typical(1.0,   1800, 1000, "putz", "plaster", "render"),
        "Gipskarton":                 _typical(0.25,   900, 1000, "gipskarton", "gipsplatte",
                                               "plasterboard", "gypsum"),
        "Dämmstoff (allgemein)":      _typical(0.035,   30, 1400, "dämmung", "daemmung", "isolierung",
                                               "wärmedämm", "insulation"),
        "Mineralwolle":               _typical(0.035,   50, 1030, "mineralwolle", "steinwolle",
                                               "glaswolle", "mineral wool"),
        "EPS":                        _typical(0.035,   20, 1450, "eps", "polystyrol", "styropor"),
        "XPS":                        _typical(0.035,   35, 1450, "xps"),
        "PUR/PIR":                    _typical(0.025,   30, 1400, "pur", "pir", "polyurethan"),
        "Holz (Nadelholz)":           _typical(0.13,   500, 1600, "holz", "timber", "wood"),
        "Holzwerkstoff (OSB)":        _typical(0.13,   650, 1700, "osb", "spanplatte", "holzwerkstoff"),
        "Stahl":                      _typical(50.0,  7800,  450, "stahl", "steel"),
        "Aluminium":                  _typical(160.0, 2800,  880, "aluminium", "aluminum"),
        "Glas":                       _typical(1.0,   2500,  750, "glas", "glass"),
        "Bitumen":                    _typical(0.23,  1100, 1000, "bitumen", "abdichtung"),
    },
    "usage_profiles": {},   # filled below
}


# --------------------------------------------------------------------------- #
# DIN 4108-2 thermal simulation (milestone 4a)
# --------------------------------------------------------------------------- #
# Evaluation of the simulation method (DIN 4108-2:2013-02, §8.4), as implemented
# here - verify against the standard before relying on a result:
#   reference operative temperature θ_b,op per summer climate region,
#   permitted overheating degree hours per year, usage time of the evaluation.
_DIN_DYN_THETA_B = {"A": 25.0, "B": 26.0, "C": 27.0}            # °C
_DIN_DYN_LIMIT = {"wohn": 1200.0, "nichtwohn": 500.0}             # Kh/a
_DIN_DYN_USAGE = {"wohn": ("all", 0, 24), "nichtwohn": ("weekdays", 7, 18)}
# Night ventilation categories of the overheating panel -> air change [1/h],
# active 23:00-06:00 while the room is warmer than outside.
_NIGHT_VENT_ACH = {"ohne": 0.0, "erhoht": 2.0, "hoch": 5.0}
_NIGHT_VENT_HOURS = (23, 6)
# Night ventilation only purges heat from a warm room (not all winter long).
_NIGHT_VENT_MIN_TEMP = 23.0
# Increased daytime air change (window ventilation) while the room is warmer
# than _DAY_VENT_MIN_TEMP and warmer than outside, 06:00-23:00.
_DAY_VENT_ACH = 3.0
_DAY_VENT_MIN_TEMP = 23.0
_DAY_VENT_HOURS = (6, 23)
# Movable sun shading: active while the solar irradiance on the window exceeds
# this value [W/m²]; modelled as switchable glazing with g · F_C.
_SHADING_SETPOINT = 200.0

_GLAZING_VT = 0.7        # visible transmittance of the simple glazing model
_R_SURFACES = 0.17       # R_si + R_se [m²K/W] when a U-value becomes a no-mass layer

# Fallback constructions where the IFC gives neither layers nor a U-value
# (typical materials from the built-in library; thicknesses in m).
_DEFAULT_CONSTRUCTIONS = {
    "Wall":    [("Kalksandstein", 0.175)],
    "Floor":   [("Stahlbeton", 0.20)],
    "Ceiling": [("Stahlbeton", 0.20)],
    "Roof":    [("Dämmstoff (allgemein)", 0.20), ("Stahlbeton", 0.20)],
}


# --------------------------------------------------------------------------- #
# Usage profiles (milestone 3)
# --------------------------------------------------------------------------- #
# Each profile: heating / cooling setpoint [°C] (None = none), occupancy hours
# [h, 0-24] on "weekdays" or "all" days, internal gains during occupancy
# [W/m² floor area] split into people / equipment / lighting, and a constant
# air change rate [1/h].  Gains of residential ≈ 100 Wh/(m²·d) and office
# ≈ 144 Wh/(m²·d) follow the order of magnitude used for DIN 4108-2
# simulations.  Typical values for early design: verify against DIN V 18599-10
# or the project brief.  The zone's thermal condition always wins over the
# profile's heating setpoint (see _zone_heating_setpoint).

_PROFILE_PSET = "BIMtoBEM_UsageProfile"
_CLIMATE_PSET = "BIMtoBEM_Climate"
_UNHEATED_PROFILE = "Unbeheizt"


def _profile(heat, cool, start, end, days, people, equipment, lighting, ach, *keywords):
    return {"heating_setpoint": heat, "cooling_setpoint": cool,
            "occupancy_start": start, "occupancy_end": end, "occupancy_days": days,
            "people_gain": people, "equipment_gain": equipment, "lighting_gain": lighting,
            "air_change_rate": ach, "keywords": list(keywords), "typical": True,
            "source": "typical value for early design - verify against DIN V 18599-10 "
                      "or the project brief"}


_DEFAULT_LIBRARIES["usage_profiles"] = {
    #                            heat  cool  from  to   days        pers equip light ach
    "Wohnen":          _profile(20.0, None,  0.0, 24.0, "all",      2.0, 1.5, 0.7, 0.5,
                                "wohn", "schlaf", "kind", "living", "bedroom", "apartment"),
    "Büro":            _profile(21.0, 26.0,  7.0, 18.0, "weekdays", 4.0, 6.0, 3.0, 0.5,
                                "büro", "buero", "office", "arbeit"),
    "Besprechung":     _profile(21.0, 26.0,  7.0, 18.0, "weekdays", 10.0, 2.0, 5.0, 0.5,
                                "besprech", "konferenz", "seminar", "meeting"),
    "Unterricht":      _profile(21.0, None,  8.0, 15.0, "weekdays", 12.0, 2.0, 5.0, 0.5,
                                "klasse", "unterricht", "schul", "classroom"),
    "Küche":           _profile(20.0, None,  6.0, 22.0, "all",      2.0, 8.0, 2.0, 0.5,
                                "küche", "kueche", "kochen", "kitchen"),
    "Sanitär":         _profile(21.0, None,  0.0, 24.0, "all",      0.0, 0.0, 1.5, 0.5,
                                "bad", "wc", "dusch", "sanit", "toilet", "bath"),
    "Verkehrsfläche":  _profile(20.0, None,  7.0, 18.0, "weekdays", 0.0, 0.0, 2.0, 0.5,
                                "flur", "treppe", "diele", "verkehr", "gang", "corridor", "stair"),
    "Lager/Nebenraum": _profile(15.0, None,  7.0, 18.0, "weekdays", 0.0, 0.0, 1.0, 0.5,
                                "lager", "abstell", "technik", "neben", "keller", "storage"),
    _UNHEATED_PROFILE: _profile(None, None,  0.0,  0.0, "all",      0.0, 0.0, 0.0, 0.5,
                                "unbeheizt", "unheated", "garage"),
}


# --------------------------------------------------------------------------- #
# Results report template (milestone 4c)
# --------------------------------------------------------------------------- #
# Self-contained HTML: charts are drawn by the embedded script from the JSON
# data (no internet, no libraries).  __TITLE__ and __DATA__ are filled in by
# _report_html.  Colours: the validated reference palette (blue / orange for
# the two series, blue-grey-red diverging for temperatures), light and dark.

_REPORT_TEMPLATE = r'''<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__</title>
<style>
:root {
  color-scheme: light;
  --surface: #fcfcfb; --page: #f9f9f7; --text: #0b0b0b; --text2: #52514e;
  --muted: #898781; --grid: #e1e0d9; --axis: #c3c2b7; --border: rgba(11,11,11,.10);
  --s1: #2a78d6; --s2: #eb6834; --crit: #d03b3b; --good: #0ca30c;
  --mid: #f0efec; --cold: #184f95; --hot: #b3302f;
}
@media (prefers-color-scheme: dark) {
  :root {
    color-scheme: dark;
    --surface: #1a1a19; --page: #0d0d0d; --text: #f0efec; --text2: #c3c2b7;
    --grid: #2c2c2a; --axis: #383835; --border: rgba(255,255,255,.10);
    --s1: #3987e5; --s2: #d95926; --mid: #383835; --cold: #86b6ef; --hot: #e66767;
  }
}
body { margin: 0; background: var(--page); color: var(--text);
       font: 14px system-ui, -apple-system, "Segoe UI", sans-serif; }
main { max-width: 1120px; margin: 0 auto; padding: 24px 16px; }
h1 { font-size: 20px; margin: 0 0 4px; }
.sub { color: var(--text2); margin: 0 0 16px; }
.filters { display: flex; gap: 12px; align-items: center; flex-wrap: wrap; margin: 0 0 16px; }
select { font: inherit; padding: 4px 8px; border-radius: 6px; border: 1px solid var(--axis);
         background: var(--surface); color: var(--text); }
.tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
         gap: 12px; margin-bottom: 16px; }
.tile { background: var(--surface); border: 1px solid var(--border); border-radius: 10px;
        padding: 12px 14px; }
.tile .k { color: var(--text2); font-size: 12px; }
.tile .v { font-size: 24px; margin-top: 4px; }
.tile .u { font-size: 12px; color: var(--text2); }
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(420px, 1fr)); gap: 16px; }
.card { background: var(--surface); border: 1px solid var(--border); border-radius: 10px;
        padding: 12px 14px; min-width: 0; }
.card h2 { font-size: 14px; margin: 0 0 2px; }
.card p { color: var(--text2); font-size: 12px; margin: 0 0 8px; }
.wide { grid-column: 1 / -1; }
.legend { display: flex; gap: 14px; font-size: 12px; color: var(--text2); margin: 0 0 4px;
          flex-wrap: wrap; }
.legend i { display: inline-block; width: 10px; height: 10px; border-radius: 2px;
            margin-right: 4px; vertical-align: -1px; }
svg { width: 100%; height: auto; display: block; }
.tick { fill: var(--muted); font-size: 10px; }
.lbl { fill: var(--text2); font-size: 10px; }
.gridl { stroke: var(--grid); stroke-width: 1; }
.axisl { stroke: var(--axis); stroke-width: 1; }
#tip { position: fixed; pointer-events: none; background: var(--surface); color: var(--text);
       border: 1px solid var(--border); border-radius: 6px; padding: 6px 8px; font-size: 12px;
       box-shadow: 0 2px 8px rgba(0,0,0,.15); display: none; white-space: nowrap; z-index: 9; }
table { border-collapse: collapse; width: 100%; font-size: 12px; }
th, td { padding: 4px 6px; border-bottom: 1px solid var(--grid); text-align: right; }
th:first-child, td:first-child { text-align: left; }
td { font-variant-numeric: tabular-nums; }
.tablewrap { max-height: 320px; overflow: auto; }
</style>
</head>
<body>
<main>
<h1>__TITLE__</h1>
<p class="sub" id="sub"></p>
<div class="filters"><label>Zone&nbsp; <select id="zone"></select></label></div>
<div class="tiles" id="tiles"></div>
<div class="grid">
  <section class="card wide"><h2>Zones compared</h2>
    <p>One bar per zone, sorted. Result: <select id="kpi"></select></p><div id="c-zones"></div></section>
  <section class="card"><h2>Monthly energy</h2>
    <p>Ideal heating and cooling per month, kWh</p><div id="c-month"></div></section>
  <section class="card"><h2>Temperature distribution</h2>
    <p>Hours per 1 K band of operative temperature, usage time only</p><div id="c-hist"></div></section>
  <section class="card wide"><h2>Temperature over the year</h2>
    <p>Operative temperature (daily mean, min–max band), outdoor daily mean, θ<sub>b,op</sub></p>
    <div id="c-year"></div></section>
  <section class="card wide"><h2>Carpet plot</h2>
    <p>Operative temperature by day of year and hour of day</p><div id="c-carpet"></div></section>
  <section class="card"><h2>Adaptive comfort (DIN EN 16798-1, category II)</h2>
    <p id="comfort-cap">Hourly operative temperature (usage time) vs running mean outdoor temperature</p>
    <div id="c-comfort"></div></section>
  <section class="card"><h2>Energy signature</h2>
    <p>Daily heating / cooling energy vs daily mean outdoor temperature, kWh/d</p><div id="c-sig"></div></section>
  <section class="card"><h2>Load duration curve</h2>
    <p>Hourly heating / cooling load sorted from highest to lowest, kW</p><div id="c-dur"></div></section>
  <section class="card"><h2>Zone table</h2>
    <p>All results per zone (same values as the charts)</p><div class="tablewrap" id="c-table"></div></section>
</div>
</main>
<div id="tip"></div>
<script id="data" type="application/json">__DATA__</script>
<script>
"use strict";
const D = JSON.parse(document.getElementById("data").textContent);
const T = D.time, N = D.out.length, M = D.meta;
const NS = "http://www.w3.org/2000/svg";
const tip = document.getElementById("tip");
const MONTHS = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();

function S(tag, attrs, parent) {
  const e = document.createElementNS(NS, tag);
  for (const k in attrs) e.setAttribute(k, attrs[k]);
  if (parent) parent.appendChild(e);
  return e;
}
function fmt(v, d) {
  if (v === null || v === undefined || isNaN(v)) return "–";
  return Number(v).toLocaleString("en", {maximumFractionDigits: d, minimumFractionDigits: d});
}
function showTip(ev, html) {
  tip.innerHTML = html; tip.style.display = "block";
  const x = ev.clientX + 14, y = ev.clientY + 14;
  tip.style.left = Math.max(4, Math.min(x, innerWidth - tip.offsetWidth - 8)) + "px";
  tip.style.top = Math.max(4, Math.min(y, innerHeight - tip.offsetHeight - 8)) + "px";
}
function hideTip() { tip.style.display = "none"; }
function nice(lo, hi, n) {
  if (!(hi > lo)) { lo -= 1; hi += 1; }
  const step0 = (hi - lo) / (n || 5), mag = Math.pow(10, Math.floor(Math.log10(step0)));
  const f = step0 / mag, step = (f < 1.5 ? 1 : f < 3 ? 2 : f < 7 ? 5 : 10) * mag;
  const a = Math.floor(lo / step) * step, b = Math.ceil(hi / step) * step, ticks = [];
  for (let v = a; v <= b + step / 2; v += step) ticks.push(+v.toFixed(10));
  return {lo: a, hi: b, ticks: ticks};
}
function lin(d0, d1, r0, r1) { return v => r0 + (v - d0) / ((d1 - d0) || 1) * (r1 - r0); }
function frame(el, W, H, m) {
  el.innerHTML = "";
  const svg = S("svg", {viewBox: `0 0 ${W} ${H}`, role: "img"}, el);
  return {svg: svg, W: W, H: H, x0: m.l, x1: W - m.r, y0: H - m.b, y1: m.t};
}
function yGrid(f, sc, ys, unit) {
  for (const t of sc.ticks) {
    const y = ys(t);
    S("line", {x1: f.x0, x2: f.x1, y1: y, y2: y, class: "gridl"}, f.svg);
    S("text", {x: f.x0 - 6, y: y + 3, "text-anchor": "end", class: "tick"}, f.svg).textContent = t + (unit || "");
  }
}
function xGrid(f, sc, xs, unit) {
  for (const t of sc.ticks) {
    const x = xs(t);
    S("line", {x1: x, x2: x, y1: f.y1, y2: f.y0, class: "gridl"}, f.svg);
    S("text", {x: x, y: f.y0 + 14, "text-anchor": "middle", class: "tick"}, f.svg).textContent = t + (unit || "");
  }
}
function baseline(f) { S("line", {x1: f.x0, x2: f.x1, y1: f.y0, y2: f.y0, class: "axisl"}, f.svg); }
function legend(el, items) {
  const d = document.createElement("div"); d.className = "legend";
  for (const it of items) {
    const s = document.createElement("span");
    s.innerHTML = `<i style="background:${it.color};${it.dash ? "height:2px;vertical-align:3px" : ""}"></i>${it.label}`;
    d.appendChild(s);
  }
  el.prepend(d);
}
// Bar with a 4px rounded data end, square at the baseline.
function vbar(svg, x, y, w, h, color) {
  if (h <= 0 || w <= 0) return null;
  const r = Math.min(4, w / 2, h);
  return S("path", {d: `M${x},${y + h}V${y + r}Q${x},${y} ${x + r},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h}Z`, fill: color}, svg);
}
function hbar(svg, x, y, w, h, color) {
  if (h <= 0 || w <= 0) return null;
  const r = Math.min(4, h / 2, w);
  return S("path", {d: `M${x},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h - r}Q${x + w},${y + h} ${x + w - r},${y + h}H${x}Z`, fill: color}, svg);
}

// ---- data helpers -------------------------------------------------------------
function zoneSeries(idx) {
  if (idx >= 0) return D.zones[idx];
  const A = D.zones.reduce((s, z) => s + (z.area || 0), 0) || 1;
  const op = new Array(N).fill(0), heat = new Array(N).fill(0), cool = new Array(N).fill(0);
  for (const z of D.zones) {
    const w = (z.area || 0) / A;
    for (let i = 0; i < N; i++) {
      op[i] += (z.op[i] === null ? 0 : z.op[i]) * w; heat[i] += z.heat[i]; cool[i] += z.cool[i];
    }
  }
  return {name: "Whole building", area: A, op: op.map(v => Math.round(v * 10) / 10), heat: heat, cool: cool};
}
const DAYS = (() => {
  const out = []; let cur = null;
  for (let i = 0; i < N; i++) {
    const k = T.m[i] * 100 + T.d[i];
    if (!cur || cur.k !== k) { cur = {k: k, m: T.m[i], d: T.d[i], i0: i, i1: i}; out.push(cur); }
    cur.i1 = i;
  }
  return out;
})();
function inUsage(i) {
  const u = M.usage;
  if (u[0] === "weekdays" && !T.wd[i]) return false;
  return T.h[i] > u[1] && T.h[i] <= u[2];
}
function kpis(z) {
  let kh = 0, hours = 0, tmax = -Infinity, heat = 0, cool = 0;
  for (let i = 0; i < N; i++) {
    heat += z.heat[i]; cool += z.cool[i];
    if (z.op[i] === null || !inUsage(i)) continue;
    tmax = Math.max(tmax, z.op[i]);
    if (z.op[i] > M.theta_b) { kh += z.op[i] - M.theta_b; hours++; }
  }
  const a = z.area || 1;
  return {heating_kwh_m2: heat / 1000 / a, cooling_kwh_m2: cool / 1000 / a, overheating_kh: kh,
          hours_above: hours, max_operative: tmax, heating_kwh: heat / 1000, cooling_kwh: cool / 1000};
}
const ZK = D.zones.map(kpis);
const KPIS = [["heating_kwh_m2", "Heating demand", "kWh/(m²·a)", 0],
              ["cooling_kwh_m2", "Cooling demand", "kWh/(m²·a)", 0],
              ["overheating_kh", "Overheating", "Kh/a", 0],
              ["max_operative", "Max. operative temperature", "°C", 1]];
const dateOf = i => `${T.d[i]} ${MONTHS[T.m[i] - 1]}, ${T.h[i] - 1}–${T.h[i]} h`;

// ---- charts ---------------------------------------------------------------------
function tiles(z) {
  const k = kpis(z), el = document.getElementById("tiles");
  const items = [["Heating demand", fmt(k.heating_kwh_m2, 0), "kWh/(m²·a)", `${fmt(k.heating_kwh, 0)} kWh/a`],
                 ["Cooling demand", fmt(k.cooling_kwh_m2, 0), "kWh/(m²·a)", `${fmt(k.cooling_kwh, 0)} kWh/a`],
                 ["Overheating", fmt(k.overheating_kh, 0), "Kh/a", `limit ${fmt(M.limit, 0)} · ${k.hours_above} h above ${M.theta_b} °C`],
                 ["Max. operative temp.", fmt(k.max_operative, 1), "°C", "in usage time"],
                 ["Floor area", fmt(z.area, 0), "m²", z.name]];
  el.innerHTML = items.map(t => `<div class="tile"><div class="k">${t[0]}</div><div class="v">${t[1]} <span class="u">${t[2]}</span></div><div class="u">${t[3]}</div></div>`).join("");
}

function zonesChart() {
  const el = document.getElementById("c-zones"), key = document.getElementById("kpi").value;
  const def = KPIS.find(k => k[0] === key);
  const rows = D.zones.map((z, i) => ({name: z.name, v: ZK[i][key], i: i})).sort((a, b) => b.v - a.v);
  const H = 24 + rows.length * 22, f = frame(el, 960, H, {l: 230, r: 60, t: 8, b: 16});
  const sc = nice(Math.min(0, ...rows.map(r => r.v)), Math.max(...rows.map(r => r.v), key === "overheating_kh" ? M.limit : 0), 6);
  const xs = lin(sc.lo, sc.hi, f.x0, f.x1);
  xGrid(f, sc, xs, "");
  rows.forEach((r, j) => {
    const y = f.y1 + j * 22;
    S("text", {x: f.x0 - 8, y: y + 13, "text-anchor": "end", class: "lbl"}, f.svg).textContent = r.name.length > 38 ? r.name.slice(0, 37) + "…" : r.name;
    const b = hbar(f.svg, xs(Math.max(0, sc.lo)), y + 3, xs(r.v) - xs(Math.max(0, sc.lo)), 14, css("--s1"));
    S("text", {x: xs(r.v) + 6, y: y + 14, class: "lbl"}, f.svg).textContent = fmt(r.v, def[3]);
    const hit = S("rect", {x: f.x0, y: y, width: f.x1 - f.x0, height: 22, fill: "transparent"}, f.svg);
    hit.addEventListener("mousemove", ev => showTip(ev, `<b>${r.name}</b><br>${def[1]}: ${fmt(r.v, def[3])} ${def[2]}`));
    hit.addEventListener("mouseleave", hideTip);
    hit.addEventListener("click", () => { zsel.value = r.i; renderZone(); });
  });
  if (key === "overheating_kh") {
    const x = xs(M.limit);
    S("line", {x1: x, x2: x, y1: f.y1, y2: f.y0, stroke: css("--crit"), "stroke-width": 1.5, "stroke-dasharray": "4 3"}, f.svg);
    S("text", {x: x + 4, y: f.y1 + 8, class: "lbl"}, f.svg).textContent = `limit ${fmt(M.limit, 0)}`;
  }
}

function monthChart(z) {
  const el = document.getElementById("c-month");
  const heat = new Array(12).fill(0), cool = new Array(12).fill(0);
  for (let i = 0; i < N; i++) { heat[T.m[i] - 1] += z.heat[i] / 1000; cool[T.m[i] - 1] += z.cool[i] / 1000; }
  const hasCool = cool.some(v => v > 0.5);
  const f = frame(el, 480, 240, {l: 44, r: 8, t: 10, b: 22});
  const sc = nice(0, Math.max(...heat, ...cool, 1), 5), ys = lin(sc.lo, sc.hi, f.y0, f.y1);
  yGrid(f, sc, ys, "");
  const gw = (f.x1 - f.x0) / 12, bw = hasCool ? (gw - 10) / 2 : gw - 10;
  for (let m = 0; m < 12; m++) {
    const gx = f.x0 + m * gw + 5;
    vbar(f.svg, gx, ys(heat[m]), bw, f.y0 - ys(heat[m]), css("--s2"));
    if (hasCool) vbar(f.svg, gx + bw + 2, ys(cool[m]), bw, f.y0 - ys(cool[m]), css("--s1"));
    S("text", {x: f.x0 + m * gw + gw / 2, y: f.y0 + 14, "text-anchor": "middle", class: "tick"}, f.svg).textContent = MONTHS[m];
    const hit = S("rect", {x: f.x0 + m * gw, y: f.y1, width: gw, height: f.y0 - f.y1, fill: "transparent"}, f.svg);
    hit.addEventListener("mousemove", ev => showTip(ev, `<b>${MONTHS[m]}</b><br>Heating ${fmt(heat[m], 0)} kWh` + (hasCool ? `<br>Cooling ${fmt(cool[m], 0)} kWh` : "")));
    hit.addEventListener("mouseleave", hideTip);
  }
  baseline(f);
  legend(el, hasCool ? [{color: css("--s2"), label: "Heating"}, {color: css("--s1"), label: "Cooling"}]
                     : [{color: css("--s2"), label: "Heating (no cooling simulated)"}]);
}

function histChart(z) {
  const el = document.getElementById("c-hist");
  const vals = []; for (let i = 0; i < N; i++) if (z.op[i] !== null && inUsage(i)) vals.push(z.op[i]);
  if (!vals.length) { el.textContent = "No hours in the usage time."; return; }
  const lo = Math.floor(Math.min(...vals)), hi = Math.ceil(Math.max(...vals)) + 1;
  const bins = new Array(hi - lo).fill(0); for (const v of vals) bins[Math.min(bins.length - 1, Math.floor(v) - lo)]++;
  const f = frame(el, 480, 240, {l: 44, r: 8, t: 10, b: 22});
  const sc = nice(0, Math.max(...bins), 5), ys = lin(sc.lo, sc.hi, f.y0, f.y1);
  yGrid(f, sc, ys, "");
  const bw = (f.x1 - f.x0) / bins.length;
  bins.forEach((n, j) => {
    vbar(f.svg, f.x0 + j * bw + 1, ys(n), Math.max(1, bw - 2), f.y0 - ys(n), css("--s1"));
    const hit = S("rect", {x: f.x0 + j * bw, y: f.y1, width: bw, height: f.y0 - f.y1, fill: "transparent"}, f.svg);
    hit.addEventListener("mousemove", ev => showTip(ev, `${lo + j}–${lo + j + 1} °C<br>${n} h`));
    hit.addEventListener("mouseleave", hideTip);
  });
  const step = Math.max(1, Math.ceil(bins.length / 10));
  for (let j = 0; j <= bins.length; j += step)
    S("text", {x: f.x0 + j * bw, y: f.y0 + 14, "text-anchor": "middle", class: "tick"}, f.svg).textContent = (lo + j) + "°";
  const xb = f.x0 + (M.theta_b - lo) * bw;
  if (xb > f.x0 && xb < f.x1) {
    S("line", {x1: xb, x2: xb, y1: f.y1, y2: f.y0, stroke: css("--crit"), "stroke-width": 1.5, "stroke-dasharray": "4 3"}, f.svg);
    S("text", {x: xb + 4, y: f.y1 + 8, class: "lbl"}, f.svg).textContent = `θb,op ${M.theta_b} °C`;
  }
  baseline(f);
}

function yearChart(z) {
  const el = document.getElementById("c-year");
  const d = DAYS.map(day => {
    let mn = Infinity, mx = -Infinity, s = 0, so = 0, n = 0;
    for (let i = day.i0; i <= day.i1; i++) {
      if (z.op[i] === null) continue;
      mn = Math.min(mn, z.op[i]); mx = Math.max(mx, z.op[i]); s += z.op[i]; so += D.out[i]; n++;
    }
    return {day: day, min: mn, max: mx, mean: n ? s / n : null, out: n ? so / n : null};
  });
  const f = frame(el, 960, 260, {l: 44, r: 12, t: 10, b: 22});
  const all = d.flatMap(v => [v.min, v.max, v.out]).filter(v => isFinite(v)).concat([M.theta_b]);
  const sc = nice(Math.min(...all), Math.max(...all), 6), ys = lin(sc.lo, sc.hi, f.y0, f.y1);
  const xs = lin(0, d.length - 1, f.x0, f.x1);
  yGrid(f, sc, ys, "°");
  let first = -1;
  d.forEach((v, j) => { if (v.day.d === 1 && v.day.m !== first) { first = v.day.m;
    S("text", {x: xs(j), y: f.y0 + 14, "text-anchor": "start", class: "tick"}, f.svg).textContent = MONTHS[v.day.m - 1]; } });
  const band = d.map((v, j) => `${xs(j)},${ys(v.max)}`).concat(d.slice().reverse().map((v, j) => `${xs(d.length - 1 - j)},${ys(v.min)}`));
  S("polygon", {points: band.join(" "), fill: css("--s1"), "fill-opacity": 0.18}, f.svg);
  const line = (key, color, w) => S("polyline", {points: d.map((v, j) => `${xs(j)},${ys(v[key])}`).join(" "),
                                       fill: "none", stroke: color, "stroke-width": w, "stroke-linejoin": "round"}, f.svg);
  line("out", css("--muted"), 1.5);
  line("mean", css("--s1"), 2);
  const yb = ys(M.theta_b);
  S("line", {x1: f.x0, x2: f.x1, y1: yb, y2: yb, stroke: css("--crit"), "stroke-width": 1.5, "stroke-dasharray": "4 3"}, f.svg);
  S("text", {x: f.x1 - 4, y: yb - 4, "text-anchor": "end", class: "lbl"}, f.svg).textContent = `θb,op ${M.theta_b} °C`;
  baseline(f);
  const cross = S("line", {y1: f.y1, y2: f.y0, stroke: css("--muted"), "stroke-width": 1, visibility: "hidden"}, f.svg);
  const hit = S("rect", {x: f.x0, y: f.y1, width: f.x1 - f.x0, height: f.y0 - f.y1, fill: "transparent"}, f.svg);
  hit.addEventListener("mousemove", ev => {
    const r = f.svg.getBoundingClientRect(), x = (ev.clientX - r.left) * f.W / r.width;
    const j = Math.max(0, Math.min(d.length - 1, Math.round((x - f.x0) / ((f.x1 - f.x0) / (d.length - 1)))));
    cross.setAttribute("x1", xs(j)); cross.setAttribute("x2", xs(j)); cross.setAttribute("visibility", "visible");
    const v = d[j];
    showTip(ev, `<b>${v.day.d} ${MONTHS[v.day.m - 1]}</b><br>Operative: mean ${fmt(v.mean, 1)} °C (${fmt(v.min, 1)}–${fmt(v.max, 1)})<br>Outdoor mean ${fmt(v.out, 1)} °C`);
  });
  hit.addEventListener("mouseleave", () => { hideTip(); cross.setAttribute("visibility", "hidden"); });
  legend(el, [{color: css("--s1"), label: "Operative (mean, min–max)"}, {color: css("--muted"), label: "Outdoor", dash: true},
              {color: css("--crit"), label: "θb,op", dash: true}]);
}

function divergingColor(t, lo, mid, hi) {
  const hex = c => [1, 3, 5].map(k => parseInt(c.slice(k, k + 2), 16));
  const mix = (a, b, u) => a.map((v, k) => Math.round(v + (b[k] - v) * u));
  const m = hex(css("--mid")), c = hex(css("--cold")), h = hex(css("--hot"));
  const rgb = t <= mid ? mix(c, m, Math.max(0, Math.min(1, (t - lo) / (mid - lo))))
                       : mix(m, h, Math.max(0, Math.min(1, (t - mid) / (hi - mid))));
  return `rgb(${rgb[0]},${rgb[1]},${rgb[2]})`;
}

function carpetChart(z) {
  const el = document.getElementById("c-carpet");
  const lo = 16, mid = 22, hi = Math.max(M.theta_b + 6, 28);
  const f = frame(el, 960, 250, {l: 44, r: 12, t: 8, b: 40});
  const cw = (f.x1 - f.x0) / DAYS.length, ch = (f.y0 - f.y1) / 24;
  DAYS.forEach((day, j) => {
    for (let i = day.i0; i <= day.i1; i++) {
      if (z.op[i] === null) continue;
      S("rect", {x: f.x0 + j * cw, y: f.y1 + (T.h[i] - 1) * ch, width: cw + 0.3, height: ch + 0.3,
                 fill: divergingColor(z.op[i], lo, mid, hi)}, f.svg);
    }
    if (day.d === 1) S("text", {x: f.x0 + j * cw, y: f.y0 + 12, class: "tick"}, f.svg).textContent = MONTHS[day.m - 1];
  });
  for (const h of [0, 6, 12, 18, 24])
    S("text", {x: f.x0 - 6, y: f.y1 + h * ch + 3, "text-anchor": "end", class: "tick"}, f.svg).textContent = h + " h";
  // colour scale
  const lx = f.x1 - 290, ly = f.y0 + 22;
  for (let k = 0; k < 44; k++) {
    const t = lo + (hi - lo) * k / 43;
    S("rect", {x: lx + k * 5, y: ly, width: 5.3, height: 8, fill: divergingColor(t, lo, mid, hi)}, f.svg);
  }
  S("text", {x: lx - 4, y: ly + 7, "text-anchor": "end", class: "tick"}, f.svg).textContent = lo + " °C";
  S("text", {x: lx + 224, y: ly + 7, class: "tick"}, f.svg).textContent = hi + " °C";
  const hit = S("rect", {x: f.x0, y: f.y1, width: f.x1 - f.x0, height: f.y0 - f.y1, fill: "transparent"}, f.svg);
  hit.addEventListener("mousemove", ev => {
    const r = f.svg.getBoundingClientRect(), x = (ev.clientX - r.left) * f.W / r.width,
          y = (ev.clientY - r.top) * f.H / r.height;
    const j = Math.floor((x - f.x0) / cw), h = Math.floor((y - f.y1) / ch);
    const day = DAYS[j]; if (!day) return;
    const i = Math.min(day.i1, day.i0 + h);
    showTip(ev, `<b>${dateOf(i)}</b><br>Operative ${fmt(z.op[i], 1)} °C<br>Outdoor ${fmt(D.out[i], 1)} °C`);
  });
  hit.addEventListener("mouseleave", hideTip);
}

function scatter(el, pts, opts) {
  // pts: [{x, y, html}] ; opts: {xlab, ylab, color, r, opacity, band(f, xs, ys)}
  const f = frame(el, 480, 260, {l: 44, r: 10, t: 10, b: 34});
  const xsN = nice(Math.min(...pts.map(p => p.x), ...(opts.xExtra || [])), Math.max(...pts.map(p => p.x), ...(opts.xExtra || [])), 5);
  const ysN = nice(Math.min(...pts.map(p => p.y), ...(opts.yExtra || [])), Math.max(...pts.map(p => p.y), ...(opts.yExtra || [])), 5);
  const xs = lin(xsN.lo, xsN.hi, f.x0, f.x1), ys = lin(ysN.lo, ysN.hi, f.y0, f.y1);
  yGrid(f, ysN, ys, ""); xGrid(f, xsN, xs, "");
  if (opts.band) opts.band(f, xs, ys);
  const g = S("g", {}, f.svg);
  for (const p of pts) S("circle", {cx: xs(p.x), cy: ys(p.y), r: p.r || opts.r, fill: p.color || opts.color,
                                    "fill-opacity": opts.opacity}, g);
  S("text", {x: (f.x0 + f.x1) / 2, y: f.H - 4, "text-anchor": "middle", class: "lbl"}, f.svg).textContent = opts.xlab;
  S("text", {x: 10, y: f.y1 + 2, class: "lbl", transform: `rotate(-90 10 ${f.y1 + 2})`, "text-anchor": "end"}, f.svg).textContent = opts.ylab;
  baseline(f);
  const hit = S("rect", {x: f.x0, y: f.y1, width: f.x1 - f.x0, height: f.y0 - f.y1, fill: "transparent"}, f.svg);
  hit.addEventListener("mousemove", ev => {
    const r = f.svg.getBoundingClientRect(), mx = (ev.clientX - r.left) * f.W / r.width,
          my = (ev.clientY - r.top) * f.H / r.height;
    let best = null, bd = 400;
    for (const p of pts) { const dx = xs(p.x) - mx, dy = ys(p.y) - my, dd = dx * dx + dy * dy; if (dd < bd) { bd = dd; best = p; } }
    if (best) showTip(ev, best.html); else hideTip();
  });
  hit.addEventListener("mouseleave", hideTip);
}

function comfortChart(z) {
  const el = document.getElementById("c-comfort");
  // running mean outdoor temperature (EN 16798-1, alpha 0.8) from daily means
  const daily = DAYS.map(day => { let s = 0; for (let i = day.i0; i <= day.i1; i++) s += D.out[i]; return s / (day.i1 - day.i0 + 1); });
  const rm = []; daily.forEach((v, j) => rm.push(j === 0 ? v : 0.8 * rm[j - 1] + 0.2 * daily[j - 1]));
  const pts = []; let above = 0, below = 0, n = 0;
  DAYS.forEach((day, j) => {
    if (rm[j] < 10 || rm[j] > 30) return;
    for (let i = day.i0; i <= day.i1; i++) {
      if (z.op[i] === null || !inUsage(i)) continue;
      const c = 0.33 * rm[j] + 18.8; n++;
      if (z.op[i] > c + 3) above++; else if (z.op[i] < c - 3) below++;
      pts.push({x: rm[j], y: z.op[i], html: `<b>${dateOf(i)}</b><br>Operative ${fmt(z.op[i], 1)} °C<br>Running mean outdoor ${fmt(rm[j], 1)} °C<br>Comfort ${fmt(c - 3, 1)}–${fmt(c + 3, 1)} °C`});
    }
  });
  document.getElementById("comfort-cap").textContent = n
    ? `Usage hours with running mean outdoor 10–30 °C: ${fmt(100 * above / n, 1)} % above, ${fmt(100 * below / n, 1)} % below the category II band`
    : "No usage hours with a running mean outdoor temperature of 10–30 °C.";
  if (!pts.length) { el.innerHTML = ""; return; }
  scatter(el, pts, {xlab: "Running mean outdoor temperature θrm [°C]", ylab: "Operative [°C]", color: css("--s1"),
    r: 1.6, opacity: 0.35, xExtra: [10, 30], yExtra: [18.8 + 3.3 - 3, 18.8 + 9.9 + 3],
    band: (f, xs, ys) => {
      const p = [[10, 0.33 * 10 + 21.8], [30, 0.33 * 30 + 21.8], [30, 0.33 * 30 + 15.8], [10, 0.33 * 10 + 15.8]];
      S("polygon", {points: p.map(q => `${xs(q[0])},${ys(q[1])}`).join(" "), fill: css("--mid"), stroke: css("--muted"), "stroke-width": 1}, f.svg);
    }});
}

function signatureChart(z) {
  const el = document.getElementById("c-sig");
  const pts = []; let hasCool = false;
  DAYS.forEach(day => {
    let h = 0, c = 0, o = 0;
    for (let i = day.i0; i <= day.i1; i++) { h += z.heat[i]; c += z.cool[i]; o += D.out[i]; }
    o /= (day.i1 - day.i0 + 1); h /= 1000; c /= 1000;
    const label = `<b>${day.d} ${MONTHS[day.m - 1]}</b><br>Outdoor mean ${fmt(o, 1)} °C`;
    if (h > 0.01) pts.push({x: o, y: h, color: css("--s2"), html: `${label}<br>Heating ${fmt(h, 1)} kWh`});
    if (c > 0.01) { hasCool = true; pts.push({x: o, y: c, color: css("--s1"), html: `${label}<br>Cooling ${fmt(c, 1)} kWh`}); }
  });
  if (!pts.length) { el.textContent = "No heating or cooling energy."; return; }
  scatter(el, pts, {xlab: "Daily mean outdoor temperature [°C]", ylab: "kWh/d", r: 2.5, opacity: 0.7, yExtra: [0]});
  legend(el, hasCool ? [{color: css("--s2"), label: "Heating"}, {color: css("--s1"), label: "Cooling"}]
                     : [{color: css("--s2"), label: "Heating"}]);
}

function durationChart(z) {
  const el = document.getElementById("c-dur");
  const heat = z.heat.map(v => v / 1000).sort((a, b) => b - a);
  const cool = z.cool.map(v => v / 1000).sort((a, b) => b - a);
  const hasCool = cool[0] > 0.01;
  const f = frame(el, 480, 240, {l: 44, r: 10, t: 10, b: 22});
  const sc = nice(0, Math.max(heat[0], cool[0], 0.1), 5), ys = lin(sc.lo, sc.hi, f.y0, f.y1);
  const xs = lin(0, N - 1, f.x0, f.x1);
  yGrid(f, sc, ys, "");
  for (const h of [0, 2000, 4000, 6000, 8000])
    S("text", {x: xs(h), y: f.y0 + 14, "text-anchor": "middle", class: "tick"}, f.svg).textContent = h + " h";
  const path = (arr, color) => {
    const step = Math.max(1, Math.floor(N / 600)), p = [];
    for (let i = 0; i < N; i += step) p.push(`${xs(i)},${ys(arr[i])}`);
    S("polyline", {points: p.join(" "), fill: "none", stroke: color, "stroke-width": 2}, f.svg);
  };
  path(heat, css("--s2")); if (hasCool) path(cool, css("--s1"));
  baseline(f);
  const hit = S("rect", {x: f.x0, y: f.y1, width: f.x1 - f.x0, height: f.y0 - f.y1, fill: "transparent"}, f.svg);
  hit.addEventListener("mousemove", ev => {
    const r = f.svg.getBoundingClientRect(), x = (ev.clientX - r.left) * f.W / r.width;
    const i = Math.max(0, Math.min(N - 1, Math.round((x - f.x0) / (f.x1 - f.x0) * (N - 1))));
    showTip(ev, `${i} h at or above:<br>Heating ${fmt(heat[i], 2)} kW` + (hasCool ? `<br>Cooling ${fmt(cool[i], 2)} kW` : ""));
  });
  hit.addEventListener("mouseleave", hideTip);
  legend(el, hasCool ? [{color: css("--s2"), label: "Heating"}, {color: css("--s1"), label: "Cooling"}]
                     : [{color: css("--s2"), label: "Heating"}]);
}

function table() {
  const el = document.getElementById("c-table");
  let h = "<table><thead><tr><th>Zone</th><th>m²</th><th>Heating kWh/m²a</th><th>Cooling kWh/m²a</th><th>Kh/a</th><th>h &gt; θb</th><th>max °C</th></tr></thead><tbody>";
  D.zones.forEach((z, i) => { const k = ZK[i];
    h += `<tr><td>${z.name}</td><td>${fmt(z.area, 0)}</td><td>${fmt(k.heating_kwh_m2, 0)}</td><td>${fmt(k.cooling_kwh_m2, 0)}</td><td>${fmt(k.overheating_kh, 0)}</td><td>${k.hours_above}</td><td>${fmt(k.max_operative, 1)}</td></tr>`; });
  el.innerHTML = h + "</tbody></table>";
}

// ---- wiring ---------------------------------------------------------------------
const zsel = document.getElementById("zone");
zsel.add(new Option("Whole building", -1));
D.zones.forEach((z, i) => zsel.add(new Option(z.name, i)));
if (D.zones.length === 1) zsel.value = 0;
const ksel = document.getElementById("kpi");
KPIS.forEach(k => ksel.add(new Option(`${k[1]} [${k[2]}]`, k[0])));
document.getElementById("sub").textContent =
  `${M.granularity} · ${D.zones.length} zone(s) · weather ${M.station} · EnergyPlus ${M.version} · ` +
  `θb,op ${M.theta_b} °C, limit ${M.limit} Kh/a, usage ${M.usage[0] === "all" ? "all hours" : "weekdays " + M.usage[1] + "–" + M.usage[2] + " h"}`;
function renderZone() {
  const z = zoneSeries(+zsel.value);
  tiles(z); monthChart(z); histChart(z); yearChart(z); carpetChart(z);
  comfortChart(z); signatureChart(z); durationChart(z);
}
function renderAll() { zonesChart(); table(); renderZone(); }
zsel.addEventListener("change", renderZone);
ksel.addEventListener("change", zonesChart);
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", renderAll);
renderAll();
</script>
</body>
</html>
'''


# =========================================================================== #
#  2  PURE CALCULATIONS
#  Maths only: numbers and lists in, numbers out. No bpy, no IFC entities.
# =========================================================================== #


# --------------------------------------------------------------------------- #
# Polygon geometry
# --------------------------------------------------------------------------- #

def _polygon_area(pts):
    n = len(pts)
    if n < 3:
        return 0.0
    s = 0.0
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return abs(s) * 0.5


def _polygon_centroid_2d(pts):
    if not pts:
        return (0.0, 0.0)
    return (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))


def _polygon_intersection_area_3d(wall_verts, win_verts, wall_normal, np):
    """Compute the area of (window polygon ∩ wall polygon) for two coplanar polygons.

    Both vertex arrays must be in the same 3D coordinate frame (space-local).
    Returns the intersection area in the same square units as the inputs (i.e.
    project-unit², so caller must still apply unit_scale²), or None on failure.

    Uses Sutherland-Hodgman clipping; works correctly for convex wall polygons
    (the typical case for rectangular wall boundary surfaces).
    Non-convex wall polygons are flagged in the returned tuple so the caller
    can surface a warning — results remain best-effort.
    Returns (area_or_None, non_convex_warning: bool).
    """
    non_convex = False
    try:
        n = np.array(wall_normal, dtype=float)
        n_len = float(np.linalg.norm(n))
        if n_len < 1e-9:
            return None, False
        n /= n_len

        # Build an orthonormal basis (u, v) in the wall plane.
        ref = np.array([0.0, 0.0, 1.0]) if abs(n[2]) < 0.9 else np.array([1.0, 0.0, 0.0])
        u = np.cross(n, ref)
        u /= np.linalg.norm(u)
        v = np.cross(n, u)

        origin = np.array(wall_verts[0], dtype=float)

        def _to_2d(verts):
            result = []
            for p in verts:
                d = np.array(p, dtype=float) - origin
                result.append((float(np.dot(d, u)), float(np.dot(d, v))))
            return result

        wall_2d = _to_2d(wall_verts)
        win_2d  = _to_2d(win_verts)

        # Convexity check: all cross-products of consecutive edges must have the
        # same sign for a convex polygon.
        nw = len(wall_2d)
        if nw >= 3:
            signs = []
            for i in range(nw):
                ax, ay = wall_2d[(i+1)%nw][0]-wall_2d[i][0], wall_2d[(i+1)%nw][1]-wall_2d[i][1]
                bx, by = wall_2d[(i+2)%nw][0]-wall_2d[(i+1)%nw][0], wall_2d[(i+2)%nw][1]-wall_2d[(i+1)%nw][1]
                cross = ax*by - ay*bx
                if abs(cross) > 1e-10:
                    signs.append(cross > 0)
            if signs and not (all(signs) or not any(signs)):
                non_convex = True

        # Sutherland-Hodgman: clip subject (window) against each edge of clip (wall).
        def _inside(p, a, b):
            return (b[0]-a[0])*(p[1]-a[1]) - (b[1]-a[1])*(p[0]-a[0]) >= -1e-12

        def _edge_intersect(p1, p2, a, b):
            dx1, dy1 = p2[0]-p1[0], p2[1]-p1[1]
            dxa, dya = b[0]-a[0], b[1]-a[1]
            denom = dx1*dya - dy1*dxa
            if abs(denom) < 1e-14:
                return ((p1[0]+p2[0])*0.5, (p1[1]+p2[1])*0.5)
            t = ((a[0]-p1[0])*dya - (a[1]-p1[1])*dxa) / denom
            return (p1[0]+t*dx1, p1[1]+t*dy1)

        clipped = list(win_2d)
        for i in range(nw):
            if not clipped:
                return 0.0, non_convex
            a, b = wall_2d[i], wall_2d[(i+1) % nw]
            out_pts = []
            nc = len(clipped)
            for j in range(nc):
                c, d = clipped[j], clipped[(j+1) % nc]
                c_in, d_in = _inside(c, a, b), _inside(d, a, b)
                if c_in:
                    out_pts.append(c)
                if c_in != d_in:
                    out_pts.append(_edge_intersect(c, d, a, b))
            clipped = out_pts

        return (_polygon_area(clipped) if len(clipped) >= 3 else 0.0), non_convex
    except Exception:
        return None, False


def _orientation(normal_local, centroid_local, center_local, space_rot, tn_offset, np):
    nlx, nly = float(normal_local[0]), float(normal_local[1])
    if math.hypot(nlx, nly) < 1e-6:
        return None, None
    out_x = float(centroid_local[0] - center_local[0])
    out_y = float(centroid_local[1] - center_local[1])
    n = np.array(normal_local, dtype=float)
    if (nlx * out_x + nly * out_y) < 0.0:
        n = -n
    g = space_rot @ n[:3]
    gx, gy = float(g[0]), float(g[1])
    if math.hypot(gx, gy) < 1e-9:
        return None, None
    proj_az = math.degrees(math.atan2(gx, gy))
    az = (proj_az - tn_offset) % 360.0
    idx = int((az + 22.5) // 45.0) % 8
    return az, CARDINALS[idx]


def _outward_normal(normal_local, centroid, space_center, np_mod):
    """Return normal pointing away from the space interior."""
    n = np_mod.array(normal_local, dtype=float)
    nlen = float(np_mod.linalg.norm(n))
    if nlen < 1e-10:
        return n
    n = n / nlen
    if space_center is not None:
        to_face = np_mod.array(centroid, dtype=float) - np_mod.array(space_center, dtype=float)
        if float(np_mod.dot(n, to_face)) < 0.0:
            n = -n
    return n


def _compute_wall_offset(normal, centroid, space_ctr, world_xf, offset_m, np_mod):
    """Return an (dx, dy, dz) offset tuple in world metres for wall-slab extrusion.

    Ensures the normal points *outward* from the space interior before
    rotating it from space-local to world frame.  Returns None when the
    normal vector is degenerate.

    Used by:
      Stage EXT – full wall thickness T   for exterior walls.
      Stage 2   – half wall thickness T/2 for cross-zone internal walls.
    """
    n = np_mod.array(normal[:3], dtype=float)
    nlen = float(np_mod.linalg.norm(n))
    if nlen < 1e-9:
        return None
    n /= nlen
    # Flip if the normal points toward the space interior rather than away.
    if space_ctr is not None:
        to_face = np_mod.array(centroid[:3]) - space_ctr[:3]
        if float(np_mod.dot(n, to_face)) < 0.0:
            n = -n
    # Rotate from space-local frame to world frame.
    if world_xf is not None:
        rot_n = world_xf[:3, :3] @ n
        rlen = float(np_mod.linalg.norm(rot_n))
        if rlen > 1e-9:
            n = rot_n / rlen
    return (float(n[0]) * offset_m,
            float(n[1]) * offset_m,
            float(n[2]) * offset_m)


# --------------------------------------------------------------------------- #
# BEM surfaces from a zone footprint (milestone 4)
# --------------------------------------------------------------------------- #
# The zone footprint (see _zone_footprint, section 6) is a closed prism: one
# wall per footprint edge plus floor and ceiling.  Vertices follow EnergyPlus'
# GlobalGeometryRules: UpperLeftCorner, Counterclockwise seen from outside, World.
#
# Evidence about the original IFC boundaries decides what lies behind each
# surface.  Vertical faces are given in plan as
#   {"seg": ((x, y), (x, y)), "normal": (nx, ny) outward unit, "thickness": T, ...}
# where "seg" is the inner face of the wall.

_MATCH_TOL = 0.05   # m, tolerance when matching footprint edges to wall faces


def _signed_area_2d(pts):
    return 0.5 * sum(pts[i][0] * pts[(i + 1) % len(pts)][1]
                     - pts[(i + 1) % len(pts)][0] * pts[i][1] for i in range(len(pts)))


def _ccw_ring(pts):
    """Polygon ring as a list of (x, y) without the closing point, counterclockwise."""
    pts = [tuple(p[:2]) for p in pts]
    if len(pts) > 1 and pts[0] == pts[-1]:
        pts = pts[:-1]
    return pts if _signed_area_2d(pts) >= 0 else pts[::-1]


def _newell_normal(verts):
    """Unnormalised polygon normal by Newell's method (right-hand rule)."""
    nx = ny = nz = 0.0
    for i, (x0, y0, z0) in enumerate(verts):
        x1, y1, z1 = verts[(i + 1) % len(verts)]
        nx += (y0 - y1) * (z0 + z1)
        ny += (z0 - z1) * (x0 + x1)
        nz += (x0 - x1) * (y0 + y1)
    return nx, ny, nz


def _footprint_walls(ring, z_lo, z_hi, min_length=0.01):
    """One wall per edge of a counterclockwise footprint ring.  Each wall:
    {"p0", "p1", "length", "normal" (outward, plan), "verts" [UL, LL, LR, UR]}."""
    walls = []
    n = len(ring)
    for i in range(n):
        p0, p1 = ring[i], ring[(i + 1) % n]
        dx, dy = p1[0] - p0[0], p1[1] - p0[1]
        length = math.hypot(dx, dy)
        if length < min_length:
            continue
        walls.append({"p0": p0, "p1": p1, "length": length,
                      "normal": (dy / length, -dx / length),    # right of a CCW edge = outside
                      "verts": [(p0[0], p0[1], z_hi), (p0[0], p0[1], z_lo),
                                (p1[0], p1[1], z_lo), (p1[0], p1[1], z_hi)]})
    return walls


def _edge_face_overlap(wall, face, tol=_MATCH_TOL):
    """Length along *wall* covered by the vertical *face*, or 0 if they do not
    belong together.  They belong together if their outward normals agree and
    the wall lies between the face's inner surface and its outer surface
    (0 .. thickness outward), i.e. wherever the standard placed the boundary."""
    nw, nf = wall["normal"], face["normal"]
    if nw[0] * nf[0] + nw[1] * nf[1] < 0.9:
        return 0.0
    a = face["seg"][0]
    mid = ((wall["p0"][0] + wall["p1"][0]) / 2, (wall["p0"][1] + wall["p1"][1]) / 2)
    depth = (mid[0] - a[0]) * nf[0] + (mid[1] - a[1]) * nf[1]
    if not (-tol <= depth <= face.get("thickness", 0.0) + tol):
        return 0.0
    ux, uy = ((wall["p1"][0] - wall["p0"][0]) / wall["length"],
              (wall["p1"][1] - wall["p0"][1]) / wall["length"])
    t = sorted(((p[0] - wall["p0"][0]) * ux + (p[1] - wall["p0"][1]) * uy) for p in face["seg"])
    return max(0.0, min(t[1], wall["length"]) - max(t[0], 0.0))


def _opposite_walls(face, others, min_overlap=0.5):
    """Wall faces of other spaces facing *face* from outside: [(distance, other)]
    for faces with opposite normals that lie outward and overlap by at least
    *min_overlap* both along the wall and in height (if heights are known),
    nearest first."""
    n = face["normal"]
    a = face["seg"][0]
    dx, dy = -n[1], n[0]                                   # along the wall
    t = sorted((p[0] - a[0]) * dx + (p[1] - a[1]) * dy for p in face["seg"])
    out = []
    for other in others:
        m = other["normal"]
        if n[0] * m[0] + n[1] * m[1] > -0.9:
            continue
        b = other["seg"][0]
        dist = (b[0] - a[0]) * n[0] + (b[1] - a[1]) * n[1]
        if dist <= 0:
            continue
        u = sorted((p[0] - a[0]) * dx + (p[1] - a[1]) * dy for p in other["seg"])
        if min(t[1], u[1]) - max(t[0], u[0]) < min_overlap:
            continue
        if face.get("z") and other.get("z"):
            if min(face["z"][1], other["z"][1]) - max(face["z"][0], other["z"][0]) < min_overlap:
                continue                                   # e.g. the basement wall below
        out.append((dist, other))
    return sorted(out, key=lambda d: d[0])


def _face_contact(face, points, tol=0.05, joint=0.10):
    """How far another element's mesh (*points*, world metres) lies flat against
    the OUTER side of the wall of *face*: (overlap along the wall, overlap in
    height) of its vertices at a distance T .. T + joint from the inner face.
    A wall with a neighbouring wall against it over a large area is not exposed
    to outdoor air (party wall), even if no space is modelled behind it."""
    n, a, T = face["normal"], face["seg"][0], face["thickness"]
    dx, dy = -n[1], n[0]
    t = sorted((p[0] - a[0]) * dx + (p[1] - a[1]) * dy for p in face["seg"])
    us, zs = [], []
    for p in points:
        dist = (p[0] - a[0]) * n[0] + (p[1] - a[1]) * n[1]
        if T - tol <= dist <= T + joint:
            us.append((p[0] - a[0]) * dx + (p[1] - a[1]) * dy)
            zs.append(p[2])
    if not us:
        return 0.0, 0.0
    ov_u = min(t[1], max(us)) - max(t[0], min(us))
    fz = face.get("z") or (min(zs), max(zs))
    ov_z = min(fz[1], max(zs)) - max(fz[0], min(zs))
    return max(ov_u, 0.0), max(ov_z, 0.0)


def _party_wall_partner(face, others, tol=0.10, min_overlap=0.5):
    """Exterior wall face of another space standing directly behind *face* (a
    party wall between two buildings, e.g. row houses), or None.

    Both faces are inner faces with outward normals.  The partner faces the
    opposite way, overlaps along the wall and in height, and lies outward at a
    distance between this wall's thickness and both thicknesses together
    (+ tol, for a joint)."""
    for dist, other in _opposite_walls(face, others, min_overlap):
        if face["thickness"] - tol <= dist <= face["thickness"] + other["thickness"] + tol:
            return other
    return None


def _best_face(wall, faces):
    """(face, overlap) with the largest overlap, or (None, 0)."""
    best, best_ov = None, 0.0
    for f in faces:
        ov = _edge_face_overlap(wall, f)
        if ov > best_ov:
            best, best_ov = f, ov
    return best, best_ov


def _window_rect(wall, pts, glass_fraction=1.0, margin=0.02):
    """Window rectangle on *wall* from the window's boundary points (world, any
    plane parallel to the wall): its extent along the wall and in height,
    clipped to the wall and shrunk about its centre to the glazed fraction.
    Returns [UL, LL, LR, UR] or None if nothing is left."""
    ux, uy = ((wall["p1"][0] - wall["p0"][0]) / wall["length"],
              (wall["p1"][1] - wall["p0"][1]) / wall["length"])
    us = [(p[0] - wall["p0"][0]) * ux + (p[1] - wall["p0"][1]) * uy for p in pts]
    zs = [p[2] for p in pts]
    z_lo, z_hi = wall["verts"][1][2], wall["verts"][0][2]
    u0, u1 = max(min(us), margin), min(max(us), wall["length"] - margin)
    z0, z1 = max(min(zs), z_lo + margin), min(max(zs), z_hi - margin)
    if u1 - u0 < 0.05 or z1 - z0 < 0.05:
        return None
    f = math.sqrt(max(0.0, min(1.0, glass_fraction)))
    uc, zc, hu, hz = (u0 + u1) / 2, (z0 + z1) / 2, (u1 - u0) / 2 * f, (z1 - z0) / 2 * f
    if 2 * hu < 0.02 or 2 * hz < 0.02:          # almost no glass left: not a usable window
        return None

    def at(u, z):
        return (wall["p0"][0] + ux * u, wall["p0"][1] + uy * u, z)
    return [at(uc - hu, zc + hz), at(uc - hu, zc - hz), at(uc + hu, zc - hz), at(uc + hu, zc + hz)]


def _horizontal_boundary(evidence, default="Adiabatic"):
    """Boundary condition of the floor or ceiling from area-weighted evidence
    [{"external", "earth", "area", ...}]: Ground / Outdoors / Adiabatic."""
    total = sum(e["area"] for e in evidence)
    ext = [e for e in evidence if e["external"]]
    if not total or sum(e["area"] for e in ext) < 0.5 * total:
        return default
    return "Ground" if any(e.get("earth") for e in ext) else "Outdoors"


def _room_surface_model(ring, z_lo, z_hi, evidence):
    """EnergyPlus-ready surfaces of one zone footprint.

    *evidence*: {"walls": [vertical faces + "external", "element"],
                 "windows": [{"pts", "normal", "thickness", "element", "kind",
                              "glass_fraction"}],
                 "floors": [...], "ceilings": [...]}  (see _horizontal_boundary)
    Returns {"surfaces": [...], "windows": [...], "warnings": [...]}; a surface is
    {"type", "verts", "boundary", "element"}, a window {"type", "verts", "wall", "element"}.
    """
    ring = _ccw_ring(ring)
    surfaces, windows, warnings = [], [], []
    walls = _footprint_walls(ring, z_lo, z_hi)
    for w in walls:
        ext_cover = sum(_edge_face_overlap(w, f) for f in evidence["walls"] if f["external"])
        external = ext_cover >= 0.5 * w["length"]
        face, _ov = _best_face(w, [f for f in evidence["walls"] if f["external"] == external])
        w["index"] = len(surfaces)
        surfaces.append({"type": "Wall", "verts": w["verts"], "element": face and face["element"],
                         "boundary": "Outdoors" if external else "Adiabatic",
                         "party": bool(face and face.get("party"))})

    def _largest(ev):
        return max(ev, key=lambda e: e["area"])["element"] if ev else None

    floor = _horizontal_boundary(evidence["floors"])
    surfaces.append({"type": "Floor", "boundary": floor, "element": _largest(evidence["floors"]),
                     "verts": [(x, y, z_lo) for x, y in reversed(ring)]})
    roof = _horizontal_boundary(evidence["ceilings"])
    surfaces.append({"type": "Roof" if roof == "Outdoors" else "Ceiling", "boundary": roof,
                     "element": _largest(evidence["ceilings"]),
                     "verts": [(x, y, z_hi) for x, y in ring]})

    for win in evidence["windows"]:
        face = {"seg": _plan_extent(win["pts"], win["normal"]), "normal": win["normal"],
                "thickness": win.get("thickness", 0.5)}
        wall, ov = _best_face_wall(walls, face)
        name = win.get("name", "window")
        if wall is None or ov <= 0:
            warnings.append(f"{name}: no matching exterior wall; not simulated.")
            continue
        if surfaces[wall["index"]]["boundary"] != "Outdoors":
            warnings.append(f"{name}: sits in a wall classified as interior; not simulated.")
            continue
        rect = _window_rect(wall, win["pts"], win.get("glass_fraction", 1.0))
        if rect is None:
            warnings.append(f"{name}: does not fit inside its wall; not simulated.")
            continue
        windows.append({"type": win.get("kind", "Window"), "verts": rect,
                        "wall": wall["index"], "element": win["element"]})
    return {"surfaces": surfaces, "windows": windows, "warnings": warnings}


def _plan_extent(pts, normal):
    """The two extreme plan points of a vertical polygon along its own direction."""
    dx, dy = -normal[1], normal[0]
    proj = sorted(((p[0] * dx + p[1] * dy), (p[0], p[1])) for p in pts)
    return proj[0][1], proj[-1][1]


def _best_face_wall(walls, face):
    """The footprint wall a vertical face (e.g. a window) belongs to: (wall, overlap)."""
    best, best_ov = None, 0.0
    for w in walls:
        ov = _edge_face_overlap(w, face)
        if ov > best_ov:
            best, best_ov = w, ov
    return best, best_ov


# --------------------------------------------------------------------------- #
# Multi-zone surfaces: walls and slabs shared between zones (milestone 4b)
# --------------------------------------------------------------------------- #
# A "unit" is one zone footprint prism (one EnergyPlus zone on one storey):
#   {"id", "zone", "ring", "z_lo", "z_hi", "evidence",
#    "floor_pieces", "ceiling_pieces"}   (pieces: see _horizontal_pieces, section 6)
# Facing walls of two units become a surface pair (or internal mass when both
# units belong to the same EnergyPlus zone); the rest of every wall is
# classified exactly as for a single room (_room_surface_model).

def _wall_point(wall, t):
    ux, uy = ((wall["p1"][0] - wall["p0"][0]) / wall["length"],
              (wall["p1"][1] - wall["p0"][1]) / wall["length"])
    return wall["p0"][0] + ux * t, wall["p0"][1] + uy * t


def _wall_param(wall, p):
    ux, uy = ((wall["p1"][0] - wall["p0"][0]) / wall["length"],
              (wall["p1"][1] - wall["p0"][1]) / wall["length"])
    return (p[0] - wall["p0"][0]) * ux + (p[1] - wall["p0"][1]) * uy


def _wall_z(wall):
    return wall["verts"][1][2], wall["verts"][0][2]


def _rect_on_wall(wall, t0, t1, z0, z1):
    """[UL, LL, LR, UR] of the part t0..t1 / z0..z1 of a footprint wall
    (counterclockwise seen from outside, like the wall itself)."""
    a, b = _wall_point(wall, t0), _wall_point(wall, t1)
    return [(a[0], a[1], z1), (a[0], a[1], z0), (b[0], b[1], z0), (b[0], b[1], z1)]


def _sub_wall(wall, t0, t1, z0, z1):
    """A footprint-wall dict for part of a wall (usable with _edge_face_overlap
    and _window_rect)."""
    return {"p0": _wall_point(wall, t0), "p1": _wall_point(wall, t1), "length": t1 - t0,
            "normal": wall["normal"], "verts": _rect_on_wall(wall, t0, t1, z0, z1)}


def _wall_claim(wa, wb, tol=0.05, max_gap=0.6, min_len=0.1):
    """Shared part of two facing walls of different units, or None:
    {"t": (t0, t1) on wa, "s": (s0, s1) on wb, "z": (z0, z1)}.  The walls must
    face each other (opposite normals) at most *max_gap* apart (wall thickness)."""
    na, nb = wa["normal"], wb["normal"]
    if na[0] * nb[0] + na[1] * nb[1] > -0.9:
        return None
    gap = (wb["p0"][0] - wa["p0"][0]) * na[0] + (wb["p0"][1] - wa["p0"][1]) * na[1]
    if not (-tol <= gap <= max_gap):
        return None
    tb = sorted(_wall_param(wa, p) for p in (wb["p0"], wb["p1"]))
    t0, t1 = max(0.0, tb[0]), min(wa["length"], tb[1])
    za, zb = _wall_z(wa), _wall_z(wb)
    z0, z1 = max(za[0], zb[0]), min(za[1], zb[1])
    if t1 - t0 < min_len or z1 - z0 < min_len:
        return None
    s = sorted(_wall_param(wb, _wall_point(wa, t)) for t in (t0, t1))
    return {"t": (t0, t1), "s": (s[0], s[1]), "z": (z0, z1), "gap": gap}


_MIN_PIECE = 0.02   # m: breakpoints closer than this merge, thinner pieces are dropped


def _snap_values(values, keep, tol=_MIN_PIECE):
    """Map each value to a cluster representative: values closer than *tol*
    collapse into one; a cluster containing a value of *keep* (the wall's own
    bounds) snaps to it."""
    out = {}
    cluster = []
    for v in sorted(set(values)) + [None]:
        if cluster and (v is None or v - cluster[0] >= tol):
            fixed = [c for c in cluster if any(abs(c - k) < 1e-9 for k in keep)]
            rep_v = fixed[0] if fixed else sum(cluster) / len(cluster)
            for c in cluster:
                out[c] = rep_v
            cluster = []
        if v is not None:
            cluster.append(v)
    return out


def _split_wall(wall, claims):
    """Split a footprint wall into rectangles: one per accepted claim
    (t0, t1, z0, z1, tag) and the rest merged per strip.  Overlapping claims
    are dropped, largest first; breakpoints closer than _MIN_PIECE merge and
    thinner pieces are dropped, so EnergyPlus never sees zero-area slivers.
    Returns [{"t", "z", "tag"}] (tag None = free)."""
    z_lo, z_hi = _wall_z(wall)
    length = wall["length"]
    tmap = _snap_values([0.0, length] + [v for c in claims for v in c[:2]], (0.0, length))
    zmap = _snap_values([z_lo, z_hi] + [v for c in claims for v in c[2:4]], (z_lo, z_hi))
    snapped = []
    for c in claims:
        t0, t1 = tmap[c[0]], tmap[c[1]]
        z0, z1 = zmap[c[2]], zmap[c[3]]
        if t1 - t0 >= _MIN_PIECE and z1 - z0 >= _MIN_PIECE:
            snapped.append((t0, t1, z0, z1, c[4]))
    accepted = []
    for c in sorted(snapped, key=lambda c: -(c[1] - c[0]) * (c[3] - c[2])):
        if all(c[1] <= a[0] + 1e-6 or a[1] <= c[0] + 1e-6 or
               c[3] <= a[2] + 1e-6 or a[3] <= c[2] + 1e-6 for a in accepted):
            accepted.append(c)
    ts = sorted({0.0, length} | {v for c in accepted for v in c[:2]})
    zs = sorted({z_lo, z_hi} | {v for c in accepted for v in c[2:4]})
    pieces = [{"t": (c[0], c[1]), "z": (c[2], c[3]), "tag": c[4]} for c in accepted]
    for t0, t1 in zip(ts, ts[1:]):
        if t1 - t0 < _MIN_PIECE:
            continue
        run = None
        for z0, z1 in zip(zs, zs[1:]):
            tm, zm = (t0 + t1) / 2, (z0 + z1) / 2
            free = not any(c[0] <= tm <= c[1] and c[2] <= zm <= c[3] for c in accepted)
            if free:
                run = (run[0], z1) if run else (z0, z1)
            elif run:
                if run[1] - run[0] >= _MIN_PIECE:
                    pieces.append({"t": (t0, t1), "z": run, "tag": None})
                run = None
        if run and run[1] - run[0] >= _MIN_PIECE:
            pieces.append({"t": (t0, t1), "z": run, "tag": None})
    return pieces


def _classify_wall_piece(sub, evidence):
    """Boundary of a free wall piece from the unit's evidence (as for one room):
    (boundary, element, party)."""
    ext_cover = sum(_edge_face_overlap(sub, f) for f in evidence["walls"] if f["external"])
    external = ext_cover >= 0.5 * sub["length"]
    face, _ov = _best_face(sub, [f for f in evidence["walls"] if f["external"] == external])
    return ("Outdoors" if external else "Adiabatic", face and face["element"],
            bool(face and face.get("party")))


def _building_surface_model(units):
    """EnergyPlus surfaces of all units, with walls and slabs between units paired.

    Returns {"zones": {zone: {"surfaces", "windows", "internal_mass"}},
             "warnings": [...]}.
    Surfaces: {"name", "type", "verts", "boundary", "partner", "element", "party",
               "pair", "pair_side"}; a pair inside one zone becomes internal mass
    {"element", "area", "type"} instead.
    Horizontal pieces carry "pair": (k, side, other_zone) from _horizontal_pieces.
    """
    warnings = []
    zones = {}
    for u in units:
        zones.setdefault(u["zone"], {"surfaces": [], "windows": [], "internal_mass": []})
        u["ring"] = _ccw_ring(u["ring"])
        u["walls"] = _footprint_walls(u["ring"], u["z_lo"], u["z_hi"], _MIN_PIECE)
        u["claims"] = [[] for _ in u["walls"]]

    # -- facing walls of different units -----------------------------------------
    pairs = []
    for i, ua in enumerate(units):
        for ub in units[i + 1:]:
            if min(ua["z_hi"], ub["z_hi"]) - max(ua["z_lo"], ub["z_lo"]) < 0.1:
                continue
            for ia, wa in enumerate(ua["walls"]):
                for ib, wb in enumerate(ub["walls"]):
                    c = _wall_claim(wa, wb)
                    if c is None:
                        continue
                    k = len(pairs)
                    pairs.append({"a": ua, "b": ub})
                    ua["claims"][ia].append((*c["t"], *c["z"], ("v", k, "A")))
                    ub["claims"][ib].append((*c["s"], *c["z"], ("v", k, "B")))

    def name_of(zone, typ):
        return f"{zone} {typ} {len(zones[zone]['surfaces']) + 1}"

    pair_names = {}
    for u in units:
        z = zones[u["zone"]]
        ev = u["evidence"]
        exterior_subs = []
        for iw, wall in enumerate(u["walls"]):
            for piece in _split_wall(wall, u["claims"][iw]):
                (t0, t1), (z0, z1), tag = piece["t"], piece["z"], piece["tag"]
                sub = _sub_wall(wall, t0, t1, z0, z1)
                if tag is not None:
                    _v, k, side = tag
                    other = pairs[k]["b"] if side == "A" else pairs[k]["a"]
                    face, _ov = _best_face(sub, ev["walls"])
                    element = face and face["element"]
                    if other["zone"] == u["zone"]:
                        if side == "A":            # one internal-mass entry per pair
                            z["internal_mass"].append({"element": element, "type": "Wall",
                                                       "area": sub["length"] * (z1 - z0)})
                        continue
                    name = name_of(u["zone"], "Wall")
                    pair_names[("v", k, side)] = name
                    z["surfaces"].append({"name": name, "type": "Wall", "verts": sub["verts"],
                                          "boundary": "Surface", "element": element,
                                          "party": False, "pair": ("v", k), "pair_side": side})
                    continue
                boundary, element, party = _classify_wall_piece(sub, ev)
                sub["index"] = len(z["surfaces"])
                z["surfaces"].append({"name": name_of(u["zone"], "Wall"), "type": "Wall",
                                      "verts": sub["verts"], "boundary": boundary,
                                      "element": element, "party": party})
                if boundary == "Outdoors":
                    exterior_subs.append(sub)

        # -- floors and ceilings (pieces prepared with Shapely in section 6) ------
        for kind, pieces, zc in (("Floor", u.get("floor_pieces", []), u["z_lo"]),
                                 ("Ceiling", u.get("ceiling_pieces", []), u["z_hi"])):
            evid = ev["floors"] if kind == "Floor" else ev["ceilings"]
            element = max(evid, key=lambda e: e["area"])["element"] if evid else None
            for piece in pieces:
                ring = _ccw_ring(piece["ring"])
                verts = ([(x, y, zc) for x, y in reversed(ring)] if kind == "Floor"
                         else [(x, y, zc) for x, y in ring])
                tag = piece.get("pair")
                if tag is not None:
                    k, side, other_zone = tag
                    if other_zone == u["zone"]:
                        if side == "A":
                            z["internal_mass"].append({"element": element, "type": kind,
                                                       "area": abs(_signed_area_2d(ring))})
                        continue
                    name = name_of(u["zone"], kind)
                    pair_names[("h", k, side)] = name
                    z["surfaces"].append({"name": name, "type": kind, "verts": verts,
                                          "boundary": "Surface", "element": element,
                                          "party": False, "pair": ("h", k), "pair_side": side})
                    continue
                boundary = _horizontal_boundary(evid)
                typ = kind if kind == "Floor" else ("Roof" if boundary == "Outdoors" else "Ceiling")
                z["surfaces"].append({"name": name_of(u["zone"], typ), "type": typ,
                                      "verts": verts, "boundary": boundary,
                                      "element": element, "party": False})

        # -- windows on the exterior wall pieces of this unit --------------------------
        for win in ev["windows"]:
            face = {"seg": _plan_extent(win["pts"], win["normal"]), "normal": win["normal"],
                    "thickness": win.get("thickness", 0.5)}
            zs = [p[2] for p in win["pts"]]
            cands = [sw for sw in exterior_subs
                     if min(_wall_z(sw)[1], max(zs)) - max(_wall_z(sw)[0], min(zs)) > 0.05]
            sub, ov = _best_face_wall(cands, face)
            if sub is None or ov <= 0:
                warnings.append(f"{u['zone']}: {win.get('name', 'window')} has no matching "
                                "exterior wall; not simulated.")
                continue
            rect = _window_rect(sub, win["pts"], win.get("glass_fraction", 1.0))
            if rect is None:
                warnings.append(f"{u['zone']}: {win.get('name', 'window')} does not fit its "
                                "wall; not simulated.")
                continue
            z["windows"].append({"type": win.get("kind", "Window"), "verts": rect,
                                 "wall": sub["index"], "element": win["element"]})

    # -- partner names; both sides of a pair share one element (mirrored construction)
    pair_element = {}
    for z in zones.values():
        for srf in z["surfaces"]:
            if srf["boundary"] == "Surface" and srf["element"] is not None:
                key = tuple(srf["pair"])
                if srf["pair_side"] == "A" or key not in pair_element:
                    pair_element[key] = srf["element"]
    for z in zones.values():
        for srf in z["surfaces"]:
            if srf["boundary"] != "Surface":
                continue
            srf["element"] = pair_element.get(tuple(srf["pair"]))
            other = "B" if srf["pair_side"] == "A" else "A"
            srf["partner"] = pair_names.get((srf["pair"][0], srf["pair"][1], other))
            if srf["partner"] is None:          # partner piece was dropped: adiabatic
                srf["boundary"] = "Adiabatic"
                warnings.append(f"{srf['name']}: interzone partner missing; adiabatic.")
    return {"zones": zones, "warnings": warnings}


# --------------------------------------------------------------------------- #
# U-value and transmission heat loss (ISO 6946, DIN EN 12831-1)
# --------------------------------------------------------------------------- #

def _u_value_from_layers(layers):
    """U = 1 / (R_si + Σ d/λ + R_se) per ISO 6946.

    *layers* is a list of (thickness_m, lambda_W_per_mK) from inside to outside
    (the order does not matter for U).  Returns None if the list is empty or a
    λ is not positive.
    """
    R = _UVAL_R_SI + _UVAL_R_SE
    for d_m, lam in layers:
        if lam <= 0:
            return None
        R += d_m / lam
    return 1.0 / R if R > _UVAL_R_SI + _UVAL_R_SE else None


def _theta_int(condition):
    """Internal design temperature [°C] per thermal condition, None if unheated."""
    return {"heated": 20.0, "low_heated": 15.0}.get(condition)


def _phi_t(h_t, a_envelope, theta_int, theta_e, delta_u_wb=0.0):
    """Φ_T = (H_T + Δu_WB · A_envelope) · (θ_int − θ_e)  [W], DIN EN 12831-1.

    Pass delta_u_wb=0.0 when the thermal-bridge supplement is disabled.
    """
    h_t_corr = h_t
    if delta_u_wb and a_envelope > 0:
        h_t_corr += delta_u_wb * a_envelope
    return h_t_corr * (theta_int - theta_e)


# --------------------------------------------------------------------------- #
# DIN 4108-2 S_zul components
# --------------------------------------------------------------------------- #

def _din_fc(sonnenschutz, g_value, verglasung):
    """F_C from DIN 4108-2 Tab. 7 for a shading type, g-value and glazing type."""
    vals = _FC_TABLE.get(sonnenschutz, (1.0, 1.0, 1.0))
    if g_value <= 0.40:
        return vals[0]
    return vals[1] if verglasung == 'dreifach' else vals[2]


def _din_s_vorh(wfr, frame_fraction, g_value, f_c):
    """S_vorh = WFR × (1 − frame fraction) × g × F_C."""
    return wfr * (1.0 - frame_fraction) * g_value * f_c


def _din_s1_value(nutzung, nachtlueftung, bauart, klimaregion):
    try:
        return _S1[nutzung][nachtlueftung][bauart][_KLIMA_IDX[klimaregion]]
    except (KeyError, IndexError):
        return 0.0


def _din_s2(f_wg, nutzung):
    a, b = _S2_PARAMS.get(nutzung, (0.060, 0.231))
    return a - b * f_wg


def _din_s3(g_value):
    return 0.03 if g_value <= 0.40 else 0.0


def _din_s4(f_neig):
    return -0.035 * f_neig


def _din_s5(f_nord):
    return 0.10 * f_nord


def _din_s6_value(bauart, passive_kuehlung):
    return _S6_VALS.get(bauart, 0.0) if passive_kuehlung else 0.0


def _din_szul_parts(nutzung, klimaregion, nachtlueftung, bauart, g_value,
                    passive_kuehlung, f_wg, f_neig=0.0, f_nord=0.0):
    """Return (s1, s2, s3, s4, s5, s6, s_zul) per DIN 4108-2 §8.3."""
    s1 = _din_s1_value(nutzung, nachtlueftung, bauart, klimaregion)
    s2 = _din_s2(f_wg, nutzung)
    s3 = _din_s3(g_value)
    s4 = _din_s4(f_neig)
    s5 = _din_s5(f_nord)
    s6 = _din_s6_value(bauart, passive_kuehlung)
    return s1, s2, s3, s4, s5, s6, s1 + s2 + s3 + s4 + s5 + s6


# --------------------------------------------------------------------------- #
# Colour scales and labels
# --------------------------------------------------------------------------- #

def _u_color(u_val, u_min, u_max):
    """Viridis: bright yellow (low U, good insulation) → dark purple (high U, poor)."""
    t = (u_val - u_min) / max(u_max - u_min, 1e-6)
    return _viridis_color(1.0 - max(0.0, min(1.0, t)))


def _viridis_color(t):
    """Linearly interpolate the viridis colormap. t ∈ [0, 1]."""
    t = max(0.0, min(1.0, t))
    n = len(_VIRIDIS) - 1
    fi = t * n
    lo, hi = int(fi), min(int(fi) + 1, n)
    f = fi - lo
    r = _VIRIDIS[lo][0] + f * (_VIRIDIS[hi][0] - _VIRIDIS[lo][0])
    g = _VIRIDIS[lo][1] + f * (_VIRIDIS[hi][1] - _VIRIDIS[lo][1])
    b = _VIRIDIS[lo][2] + f * (_VIRIDIS[hi][2] - _VIRIDIS[lo][2])
    return (r, g, b)


def _count_color(n, n_max):
    """Colour for an element with *n* missing items out of a worst case *n_max*:
    0 -> green, 1 -> yellow, n_max -> red (linear in between)."""
    if n <= 0:
        return _READINESS_COLORS["ok"]
    t = (n - 1) / (n_max - 1) if n_max > 1 else 1.0
    t = max(0.0, min(1.0, t))
    lo, hi = _COUNT_RAMP
    return tuple(lo[i] + t * (hi[i] - lo[i]) for i in range(3))


# Temperature colours for the year view: cold blue - neutral grey - hot red,
# the same diverging scale as the carpet plot of the report.
_TEMP_COLD = (0.094, 0.310, 0.584)     # #184f95
_TEMP_MID = (0.941, 0.937, 0.925)      # #f0efec
_TEMP_HOT = (0.702, 0.188, 0.184)      # #b3302f


def _temp_color(t, lo, mid, hi):
    """RGB (0..1) of temperature *t* on the diverging scale lo .. mid .. hi."""
    def mix(a, b, u):
        u = max(0.0, min(1.0, u))
        return tuple(a[k] + (b[k] - a[k]) * u for k in range(3))
    if t <= mid:
        return mix(_TEMP_COLD, _TEMP_MID, (t - lo) / ((mid - lo) or 1.0))
    return mix(_TEMP_MID, _TEMP_HOT, (t - mid) / ((hi - mid) or 1.0))


def _temp_scale(theta_b):
    """(lo, mid, hi) of the year view, matching the report: 16 / 22 / θ_b + 6 °C."""
    return 16.0, 22.0, max(theta_b + 6.0, 28.0)


_MONTH_NAMES = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct",
                "Nov", "Dec")


def _fill_value_ok(field, value):
    """True if *value* lies in the plausible range of fill-in *field*."""
    lo, hi = _FILL_FIELDS[field][4], _FILL_FIELDS[field][5]
    return lo <= value <= hi


def _library_match(library, name):
    """Best library entry for an IFC material name, as (key, entry), or None.

    1. Exact name, case-insensitive, ignoring a trailing ID number
       ("Stahlbeton 2816491304" -> "stahlbeton").
    2. Otherwise the entry with the longest keyword found in the name, so
       "stahlbeton" beats "beton".  Keywords of up to 3 letters (eps, pur, osb)
       must stand as a whole word; longer ones may be part of a compound
       ("Ortbeton" matches "beton").
    """
    import re
    full = (name or "").strip().lower()
    low = re.sub(r"[\s_-]*\d+$", "", full)       # without a trailing ID number
    if not low:
        return None
    for candidate in (full, low):                 # "Mineralwolle 035": the number may matter
        for key, entry in library.items():
            if key.strip().lower() == candidate:
                return key, entry
    best, best_len = None, 0
    for key, entry in library.items():
        for kw in entry.get("keywords", []):
            kw = kw.lower()
            if len(kw) <= 3:
                hit = re.search(rf"(?<![a-zäöüß]){re.escape(kw)}(?![a-zäöüß])", low)
            else:
                hit = kw in low
            if hit and len(kw) > best_len:
                best, best_len = (key, entry), len(kw)
    return best


def _library_source(key, entry):
    """Source label written to the IFC for a value taken from a library entry."""
    return f"typical: {key}" if entry.get("typical") else f"library: {key}"


# ---- Climate and usage (milestone 3) ---------------------------------------

def _parse_epw_location(first_line):
    """Location from the first line of an EPW weather file:
    LOCATION,City,State,Country,Source,WMO,Latitude,Longitude,TimeZone,Elevation
    Returns a dict, or None if the line is not an EPW LOCATION record."""
    parts = [p.strip() for p in (first_line or "").split(",")]
    if len(parts) < 10 or parts[0].upper() != "LOCATION":
        return None
    try:
        return {"city": parts[1], "country": parts[3], "source": parts[4], "wmo": parts[5],
                "latitude": float(parts[6]), "longitude": float(parts[7]),
                "time_zone": float(parts[8]), "elevation": float(parts[9])}
    except ValueError:
        return None


def _dms_to_deg(dms):
    """IFC compound plane angle (degrees, minutes, seconds[, millionths]) -> decimal
    degrees.  The sign of the first non-zero component applies to the whole angle."""
    if not dms:
        return None
    parts = list(dms) + [0] * (4 - len(dms))
    sign = -1.0 if any(p < 0 for p in parts) else 1.0
    d, m, s, u = (abs(p) for p in parts[:4])
    return sign * (d + m / 60.0 + (s + u / 1e6) / 3600.0)


def _distance_km(lat1, lon1, lat2, lon2):
    """Great-circle distance in km (haversine)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(a))


def _zone_heating_setpoint(profile, condition):
    """Heating setpoint for a zone: the thermal condition wins over the profile.
    heated -> profile value, low_heated -> 15 °C (as for Φ_T), unheated -> None."""
    if condition == "heated":
        return profile.get("heating_setpoint")
    return _theta_int(condition) if condition == "low_heated" else None


def _parse_epw_ground_temperatures(header_lines):
    """Monthly ground temperatures [°C] (12 values) of the DEEPEST depth in an
    EPW header line "GROUND TEMPERATURES,n,{depth,cond,dens,spec,Jan..Dec}*n".
    The deepest set (usually 4 m) swings least and comes closest to the ground
    under a building; the 0.5 m set follows the outdoor seasons far too closely.
    Returns None if absent."""
    for line in header_lines:
        parts = [p.strip() for p in line.split(",")]
        if parts and parts[0].upper() == "GROUND TEMPERATURES":
            try:
                n = int(parts[1])
                sets = []
                for i in range(n):
                    base = 2 + i * 16
                    sets.append((float(parts[base]), [float(v) for v in parts[base + 4:base + 16]]))
                return max(sets)[1] if sets else None
            except (ValueError, IndexError):
                return None
    return None


def _rotate_to_true_north(verts, true_north_deg):
    """Rotate model coordinates so that +Y points to true north.
    *true_north_deg* is the angle of true north measured clockwise from the
    model's +Y axis (see _true_north_offset_deg); EnergyPlus ignores its own
    north axis when world coordinates are used, so the geometry is turned."""
    a = math.radians(true_north_deg)
    c, s = math.cos(a), math.sin(a)
    return [(x * c - y * s, x * s + y * c, z) for x, y, z in verts]


_WEEKDAYS = {"MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY"}


def _in_usage_time(day_type, hour_end, usage):
    """True if the hour ending at *hour_end* (1..24, EnergyPlus convention) on
    *day_type* lies in the usage time ("all" / "weekdays", start, end)."""
    days, start, end = usage
    if days == "weekdays" and (day_type or "").upper() not in _WEEKDAYS:
        return False
    return start < hour_end <= end


def _overheating_degree_hours(rows, theta_b, usage):
    """DIN 4108-2 overheating degree hours: Σ max(θ_op − θ_b, 0) · 1 h over the
    hours of the usage time.  *rows* are (day_type, hour_end, θ_op) per hour.
    Returns (Kh, hours above θ_b, maximum θ_op in the usage time)."""
    kh, hours, t_max = 0.0, 0, None
    for day_type, hour_end, t in rows:
        if not _in_usage_time(day_type, hour_end, usage):
            continue
        t_max = t if t_max is None else max(t_max, t)
        if t > theta_b:
            kh += t - theta_b
            hours += 1
    return kh, hours, t_max


def _dominant(pairs):
    """Key with the largest summed weight from (key, weight) pairs, None if empty."""
    totals = {}
    for key, weight in pairs:
        totals[key] = totals.get(key, 0.0) + max(weight, 0.0)
    return max(totals, key=lambda k: (totals[k], k)) if totals else None


def _wfr_to_color(wfr_pct):
    """Map WFR percentage to RGB.
    0%  → neutral grey.
    >0% → viridis inverted in 5% steps (higher WFR = darker / more purple).
    Steps cap at 50%+."""
    if wfr_pct <= 0.0:
        return (0.55, 0.55, 0.55)
    step = min(int(wfr_pct / 5.0), 10)   # 1..10 for 5%..50%+
    t = 1.0 - step / 10.0                 # invert: step 10 → t=0 (dark)
    return _viridis_color(t)


def _zone_color(idx, condition):
    if condition == "low_heated":
        palette = _LOW_ZONE_COLORS
    elif condition == "unheated":
        palette = _COOL_ZONE_COLORS
    else:
        palette = _WARM_ZONE_COLORS
    return palette[idx % len(palette)]


def _cond_label(condition):
    return {"heated": "beheizt", "low_heated": "niedrig beheizt", "unheated": "unbeheizt"}.get(condition, condition)


# =========================================================================== #
#  3  IFC READING / WRITING
#  Access to the IFC model via IfcOpenShell / Bonsai. No Blender UI or scene settings.
#  Writing only ever fills in missing values (see "IFC writing" at the end).
# =========================================================================== #


# --------------------------------------------------------------------------- #
# Library access (deferred imports)
# --------------------------------------------------------------------------- #

def _get_ifc_tools():
    try:
        import bonsai.tool as tool
        import ifcopenshell.util.element as ue
        return tool, ue
    except Exception:
        return None, None


def _get_geom_tools():
    try:
        import numpy as np
        import ifcopenshell.util.placement as placement
        return np, placement
    except Exception:
        return None, None


# --------------------------------------------------------------------------- #
# Units
# --------------------------------------------------------------------------- #

def _get_unit_scale(model):
    """Return factor to convert the project length unit to metres.

    E.g. 0.001 for a project modelled in mm, 1.0 for metres.
    Reads IfcUnitAssignment; falls back to 1.0 when the unit cannot be
    determined so that m-based projects are never broken.
    """
    try:
        for assignment in model.by_type("IfcUnitAssignment"):
            for unit in (assignment.Units or []):
                if not hasattr(unit, "UnitType") or unit.UnitType != "LENGTHUNIT":
                    continue
                if unit.is_a("IfcSIUnit"):
                    prefix_map = {
                        "MILLI": 1e-3,
                        "CENTI": 1e-2,
                        "DECI":  1e-1,
                        None:    1.0,
                        "KILO":  1e3,
                    }
                    return prefix_map.get(getattr(unit, "Prefix", None), 1.0)
                if unit.is_a("IfcConversionBasedUnit"):
                    cf = getattr(unit, "ConversionFactor", None)
                    if cf is not None:
                        return float(getattr(cf, "ValueComponent", 1.0))
    except Exception:
        pass
    return 1.0


# --------------------------------------------------------------------------- #
# Quantity lookup (set-name agnostic)
# --------------------------------------------------------------------------- #

def _find_quantity(element, ue, names):
    qtos = ue.get_psets(element, qtos_only=True) or {}
    for name in names:
        for set_name, qset in qtos.items():
            value = qset.get(name)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return float(value), f"{set_name}.{name}"
    return None, None


# --------------------------------------------------------------------------- #
# Elements and boundaries
# --------------------------------------------------------------------------- #

def _is_external_wall(wall, ue):
    try:
        pset = ue.get_pset(wall, "Pset_WallCommon")
        if pset and "IsExternal" in pset:
            return bool(pset.get("IsExternal"))
    except Exception:
        pass
    return False


def _is_external_opening(el, ue):
    pset_name = "Pset_DoorCommon" if el.is_a("IfcDoor") else "Pset_WindowCommon"
    try:
        pset = ue.get_pset(el, pset_name)
        if pset and "IsExternal" in pset:
            return bool(pset.get("IsExternal"))
    except Exception:
        pass
    return None


def _boundary_is_external(rel):
    flag = getattr(rel, "InternalOrExternalBoundary", None) or ""
    return flag.upper().startswith("EXTERNAL")


def _opening_host_wall(el, model):
    opening = None
    fills = getattr(el, "FillsVoids", None)
    if fills:
        for rel_fill in fills:
            opening = getattr(rel_fill, "RelatingOpeningElement", None)
            if opening: break
    else:
        for rel_fill in model.by_type("IfcRelFillsElement"):
            if getattr(rel_fill, "RelatedBuildingElement", None) == el:
                opening = getattr(rel_fill, "RelatingOpeningElement", None)
                if opening: break
    if not opening:
        return None
    voids = getattr(opening, "VoidsElements", None)
    if voids:
        for rel_void in voids:
            host = getattr(rel_void, "RelatingBuildingElement", None)
            if host: return host
    else:
        for rel_void in model.by_type("IfcRelVoidsElement"):
            if getattr(rel_void, "RelatedOpeningElement", None) == opening:
                host = getattr(rel_void, "RelatingBuildingElement", None)
                if host: return host
    return None


def _wall_openings(wall):
    out = []
    for rel_void in (getattr(wall, "HasOpenings", None) or []):
        opening = getattr(rel_void, "RelatedOpeningElement", None)
        if opening is None:
            continue
        for rel_fill in (getattr(opening, "HasFillings", None) or []):
            filler = getattr(rel_fill, "RelatedBuildingElement", None)
            if filler is not None and (filler.is_a("IfcWindow") or filler.is_a("IfcDoor")):
                out.append(filler)
    return out


def _wall_quantity_area(wall, ue):
    area, src = _find_quantity(wall, ue, ["GrossSideArea", "NetSideArea"])
    if area is not None:
        return area, src
    length, _ = _find_quantity(wall, ue, ["Length"])
    height, _ = _find_quantity(wall, ue, ["Height"])
    if length and height:
        return length * height, "Length*Height"
    return None, None


def _wall_gross_area(wall, ue):
    area, _ = _find_quantity(wall, ue, ["GrossSideArea"])
    if area is not None:
        return float(area)
    length, _ = _find_quantity(wall, ue, ["Length"])
    height, _ = _find_quantity(wall, ue, ["Height"])
    if length and height:
        return float(length) * float(height)
    return None


def _get_frame_thickness(el, ue):
    """Return FrameThickness (project length units) for a window or door, or None.

    Search order (most to least standard):
      Windows: Pset_WindowCommon.FrameThickness on element → on type →
               any pset on element → any pset on type
      Doors:   Pset_DoorCommon.FrameThickness on element → on type →
               any pset on element → any pset on type → LiningThickness
               in any pset → IfcDoorLiningProperties.LiningThickness
    """
    def _any_pset(entity, *prop_names):
        for pset_data in (ue.get_psets(entity, psets_only=True) or {}).values():
            if not isinstance(pset_data, dict):
                continue
            for name in prop_names:
                v = pset_data.get(name)
                if v is not None:
                    return v
        return None

    el_type = ue.get_type(el)

    if el.is_a("IfcWindow"):
        T = ue.get_pset(el, "Pset_WindowCommon", "FrameThickness")
        if T is None and el_type:
            T = ue.get_pset(el_type, "Pset_WindowCommon", "FrameThickness")
        if T is None:
            T = _any_pset(el, "FrameThickness")
        if T is None and el_type:
            T = _any_pset(el_type, "FrameThickness")
        return T

    elif el.is_a("IfcDoor"):
        T = ue.get_pset(el, "Pset_DoorCommon", "FrameThickness")
        if T is None and el_type:
            T = ue.get_pset(el_type, "Pset_DoorCommon", "FrameThickness")
        if T is None:
            T = _any_pset(el, "FrameThickness")
        if T is None and el_type:
            T = _any_pset(el_type, "FrameThickness")
        if T is None:
            T = _any_pset(el, "LiningThickness")
        if T is None and el_type:
            T = _any_pset(el_type, "LiningThickness")
        if T is None and el_type:
            for pset in getattr(el_type, "HasPropertySets", []) or []:
                if pset.is_a("IfcDoorLiningProperties"):
                    T = getattr(pset, "LiningThickness", None)
                    if T is not None:
                        break
        return T

    return None


def _opening_glass_fraction(el, ue, unit_scale):
    """Return (glass_fraction, had_data) for a window or door.

    glass_fraction = (H - 2T)(W - 2T) / (H * W) where T = FrameThickness.
    H and W are read from standard BaseQuantities first, then direct IFC attributes.
    Returns fraction=1.0 for windows without frame data (conservative: assume all glass).
    Returns fraction=0.0 for doors without frame data (door is ignored in frame aggregation).
    """
    kind = "Door" if el.is_a("IfcDoor") else "Window"
    fallback = (0.0 if kind == "Door" else 1.0, False)

    T = _get_frame_thickness(el, ue)
    if T is None:
        return fallback
    # Pset values are in project length units; unit_scale converts to SI (m)
    T_m = T * unit_scale

    # BaseQuantities are already in SI; direct attributes need unit_scale
    H_m, _ = _find_quantity(el, ue, ["Height", "OverallHeight"])
    W_m, _ = _find_quantity(el, ue, ["Width", "OverallWidth"])
    if H_m is None:
        raw = getattr(el, "OverallHeight", None)
        H_m = float(raw) * unit_scale if raw is not None else None
    if W_m is None:
        raw = getattr(el, "OverallWidth", None)
        W_m = float(raw) * unit_scale if raw is not None else None

    if H_m is None or W_m is None:
        return fallback

    gross = H_m * W_m
    if gross <= 0:
        return fallback

    glass = max(0.0, (H_m - 2 * T_m) * (W_m - 2 * T_m))
    return (glass / gross, True)


def _opening_quantity_area(el, ue, scale=1.0):
    area, _ = _find_quantity(el, ue, ["Area"])
    if area is not None:
        return area  # IfcElementQuantity values are in SI (m²)
    w = getattr(el, "OverallWidth", None)
    h = getattr(el, "OverallHeight", None)
    if w and h:
        # OverallWidth / OverallHeight are raw IFC attributes stored in the
        # project length unit (e.g. mm), so apply scale² to get m².
        return float(w) * float(h) * (scale * scale)
    return None


# --------------------------------------------------------------------------- #
# U-values from IFC data
# --------------------------------------------------------------------------- #

def _classify_element_kind(el, rel=None):
    """Return 'Wall', 'Window', 'Door', 'Roof', 'Floor', or None."""
    if el.is_a("IfcWindow"):
        return "Window"
    if el.is_a("IfcDoor"):
        return "Door"
    if el.is_a("IfcWall") or el.is_a("IfcWallStandardCase"):
        return "Wall"
    if el.is_a("IfcRoof"):
        return "Roof"
    if el.is_a("IfcSlab"):
        pt = (getattr(el, "PredefinedType", None) or "").upper()
        if pt == "ROOF":
            return "Roof"
        if pt in ("FLOOR", "BASESLAB"):
            return "Floor"
        if rel is not None:
            flag = (getattr(rel, "InternalOrExternalBoundary", None) or "").upper()
            if "EARTH" in flag:
                return "Floor"
        return "Roof"
    if el.is_a("IfcCovering"):
        pt = (getattr(el, "PredefinedType", None) or "").upper()
        if pt == "ROOFING":
            return "Roof"
    return None


def _u_from_pset(el, ue, kind):
    """ThermalTransmittance: standard pset on element → on type → any pset."""
    entry = _UVAL_PSET.get(kind)
    if entry:
        u = ue.get_pset(el, entry[0], entry[1])
        if u is not None:
            return float(u)
        el_type = ue.get_type(el)
        if el_type is not None:
            u = ue.get_pset(el_type, entry[0], entry[1])
            if u is not None:
                return float(u)
    for pset_data in (ue.get_psets(el, psets_only=True) or {}).values():
        if not isinstance(pset_data, dict):
            continue
        v = pset_data.get("ThermalTransmittance")
        if v is not None:
            return float(v)
    el_type = ue.get_type(el)
    if el_type is not None:
        for pset_data in (ue.get_psets(el_type, psets_only=True) or {}).values():
            if not isinstance(pset_data, dict):
                continue
            v = pset_data.get("ThermalTransmittance")
            if v is not None:
                return float(v)
    return None


def _element_layer_set(el, ue):
    """IfcMaterialLayerSet of an element, looked up on the element first, then
    on its type.  Returns None if neither has one."""
    def _get_layer_set(entity):
        for assoc in (getattr(entity, "HasAssociations", None) or []):
            if not assoc.is_a("IfcRelAssociatesMaterial"):
                continue
            mat = assoc.RelatingMaterial
            if mat.is_a("IfcMaterialLayerSetUsage"):
                return mat.ForLayerSet
            if mat.is_a("IfcMaterialLayerSet"):
                return mat
        return None

    layer_set = _get_layer_set(el)
    if layer_set is None:
        el_type = ue.get_type(el)
        if el_type is not None:
            layer_set = _get_layer_set(el_type)
    return layer_set


def _material_thermal_props(mat, ue):
    """Thermal properties of an IfcMaterial as floats (None where missing):
    lambda [W/(m·K)], density [kg/m³], heat_capacity [J/(kg·K)]."""
    def _num(pset, prop):
        try:
            v = ue.get_pset(mat, pset, prop)
            return float(v) if v is not None else None
        except Exception:
            return None
    return {
        "lambda":        _num("Pset_MaterialThermal", "ThermalConductivity"),
        "density":       _num("Pset_MaterialCommon", "MassDensity"),
        "heat_capacity": _num("Pset_MaterialThermal", "SpecificHeatCapacity"),
    }


def _window_g_value(el, ue):
    """Total solar energy transmittance g of a window or door, from any
    property set of the element or its type (usually
    Pset_DoorWindowGlazingType.SolarHeatGainTransmittance).  None if absent."""
    for entity in (el, ue.get_type(el)):
        if entity is None:
            continue
        for pset_data in (ue.get_psets(entity, psets_only=True) or {}).values():
            if isinstance(pset_data, dict) and pset_data.get("SolarHeatGainTransmittance") is not None:
                return float(pset_data["SolarHeatGainTransmittance"])
    return None


def _u_from_layers(el, ue, unit_scale):
    """R = R_si + Σ(d/λ) + R_se per ISO 6946.  Returns None if data incomplete."""
    layer_set = _element_layer_set(el, ue)
    if layer_set is None:
        return None

    layers = []
    for layer in (getattr(layer_set, "MaterialLayers", None) or []):
        d = getattr(layer, "LayerThickness", None)
        if d is None:
            return None
        mat = getattr(layer, "Material", None)
        if mat is None:
            return None
        lam = ue.get_pset(mat, "Pset_MaterialThermal", "ThermalConductivity")
        if lam is None:
            return None
        layers.append((float(d) * unit_scale, float(lam)))

    return _u_value_from_layers(layers)


def _space_envelope_elements(space, ue):
    """Yield (element, boundary_rel, kind) for every external envelope element
    bounding *space*, each element once.  kind is Wall / Window / Door / Roof /
    Floor.  Used by the U-value calculator and the BEM readiness check, so both
    agree on what belongs to the envelope.

    An element counts as external if its space boundary is flagged EXTERNAL,
    or - for walls, windows and doors - if its property sets say so.
    """
    seen = set()
    for rel in (getattr(space, "BoundedBy", None) or []):
        if not rel.is_a("IfcRelSpaceBoundary"):
            continue
        el = getattr(rel, "RelatedBuildingElement", None)
        if el is None:
            continue

        is_ext = _boundary_is_external(rel)
        if not is_ext:
            if el.is_a("IfcWall") or el.is_a("IfcWallStandardCase"):
                if not _is_external_wall(el, ue):
                    continue
            elif el.is_a("IfcWindow") or el.is_a("IfcDoor"):
                if _is_external_opening(el, ue) is not True:
                    continue
            else:
                continue

        gid = el.GlobalId
        if gid in seen:
            continue
        seen.add(gid)

        kind = _classify_element_kind(el, rel)
        if kind is None:
            continue
        yield el, rel, kind


# --------------------------------------------------------------------------- #
# Spaces and storeys
# --------------------------------------------------------------------------- #

def _get_space_usage_type(entity):
    for rel in (getattr(entity, "IsTypedBy", None) or []):
        stype = getattr(rel, "RelatingType", None)
        if stype is not None and stype.is_a("IfcSpaceType"):
            ln = getattr(stype, "LongName", None) or ""
            if ln:
                return str(ln)
            nm = getattr(stype, "Name", None) or ""
            if nm:
                return str(nm)
    return ""


def _get_storey(entity):
    """Return the Name of the IfcBuildingStorey containing this space, or ''.

    Checks both relationship types used in IFC files:
    - IfcRelContainedInSpatialStructure (ContainedInStructure) — IFC4 elements
    - IfcRelAggregates (Decomposes) — how most IFC2x3/4 files nest spaces
    """
    try:
        for rel in (getattr(entity, "ContainedInStructure", None) or []):
            container = getattr(rel, "RelatingStructure", None)
            if container is not None and container.is_a("IfcBuildingStorey"):
                return getattr(container, "Name", None) or ""
        for rel in (getattr(entity, "Decomposes", None) or []):
            container = getattr(rel, "RelatingObject", None)
            if container is not None and container.is_a("IfcBuildingStorey"):
                return getattr(container, "Name", None) or ""
    except Exception:
        pass
    return ""


# --------------------------------------------------------------------------- #
# Boundary geometry (space-local frame)
# --------------------------------------------------------------------------- #

def _boundary_plane(rel):
    cg = getattr(rel, "ConnectionGeometry", None)
    if cg is None or not cg.is_a("IfcConnectionSurfaceGeometry"):
        return None, None
    surf = getattr(cg, "SurfaceOnRelatingElement", None)
    if surf is None:
        return None, None
    if surf.is_a("IfcCurveBoundedPlane"):
        return surf.BasisSurface, surf.OuterBoundary
    if surf.is_a("IfcCurveBoundedSurface"):
        bnds = getattr(surf, "Boundaries", None) or []
        outer = None
        for b in bnds:
            if b.is_a("IfcOuterBoundaryCurve"):
                outer = b
                break
        if outer is None and bnds:
            outer = bnds[0]
        return surf.BasisSurface, outer
    return None, None


def _curve_points_2d(curve):
    pts = []
    if curve is None:
        return pts
    if curve.is_a("IfcPolyline"):
        for p in curve.Points:
            c = p.Coordinates
            pts.append((float(c[0]), float(c[1])))
    elif curve.is_a("IfcIndexedPolyCurve"):
        plist = getattr(curve, "Points", None)
        coords = getattr(plist, "CoordList", None) or []
        for c in coords:
            pts.append((float(c[0]), float(c[1])))
    elif curve.is_a("IfcCompositeCurve") or curve.is_a("IfcBoundaryCurve"):
        for seg in (getattr(curve, "Segments", None) or []):
            parent = getattr(seg, "ParentCurve", None)
            sub = _curve_points_2d(parent)
            if pts and sub and pts[-1] == sub[0]:
                sub = sub[1:]
            pts.extend(sub)
    return pts


def _boundary_geometry(rel, np, placement, scale=1.0):
    plane, outer = _boundary_plane(rel)
    if plane is None or outer is None:
        return None
    pts = _curve_points_2d(outer)
    if len(pts) < 3:
        return None
    area = _polygon_area(pts)
    if area <= 0.0:
        return None
    # _polygon_area result is in project length units squared (e.g. mm²);
    # multiply by scale² to convert to m².
    area = area * scale * scale
    cu, cv = _polygon_centroid_2d(pts)
    pos = getattr(plane, "Position", None)
    if pos is None:
        return None
    try:
        m = placement.get_axis2placement(pos)
    except Exception:
        return None
    centroid_local = m @ np.array([cu, cv, 0.0, 1.0])
    normal_local = np.array(m[:3, 2], dtype=float)
    verts_local = np.array(
        [m @ np.array([x, y, 0.0, 1.0]) for x, y in pts], dtype=float
    )[:, :3]
    return float(area), np.array(centroid_local[:3], dtype=float), normal_local, verts_local


# --------------------------------------------------------------------------- #
# True north
# --------------------------------------------------------------------------- #

def _true_north_offset_deg(model):
    try:
        for ctx in model.by_type("IfcGeometricRepresentationContext"):
            if ctx.is_a("IfcGeometricRepresentationSubContext"):
                continue
            tn = getattr(ctx, "TrueNorth", None)
            if tn is not None and tn.DirectionRatios:
                dr = tn.DirectionRatios
                return math.degrees(math.atan2(dr[0], dr[1]))
    except Exception:
        pass
    return 0.0


# --------------------------------------------------------------------------- #
# Main per-space query
# --------------------------------------------------------------------------- #

def query_space(space, model, ue):
    out = {
        "net_floor_area": None,
        "net_volume": None,
        "ext_wall_count": 0,
        "total_wall_area": 0.0,
        "total_opening_area": 0.0,
        "window_area": 0.0,
        "door_area": 0.0,
        "wwr": None,
        "wall_area_source": "",
        "openings": [],
        "orient": {c: {"wall": 0.0, "opening": 0.0, "wwr": None} for c in CARDINALS},
        "notes": [],
    }

    out["net_floor_area"], _ = _find_quantity(space, ue, ["NetFloorArea"])
    out["net_volume"], _ = _find_quantity(space, ue, ["NetVolume"])
    if out["net_floor_area"] is None:
        out["notes"].append("No NetFloorArea quantity found on this space.")
    if out["net_volume"] is None:
        out["notes"].append("No NetVolume quantity found on this space.")

    unit_scale = _get_unit_scale(model)

    boundaries = [r for r in (getattr(space, "BoundedBy", None) or [])
                  if r.is_a("IfcRelSpaceBoundary")]
    if not boundaries:
        out["notes"].append(
            "Space has no IfcRelSpaceBoundary; cannot determine bounding walls. "
            "Generate 2nd-level space boundaries to enable the ratio."
        )
        return out

    np, placement = _get_geom_tools()
    space_rot = None
    tn_offset = 0.0
    if np is not None and getattr(space, "ObjectPlacement", None) is not None:
        try:
            space_rot = placement.get_local_placement(space.ObjectPlacement)[:3, :3]
            tn_offset = _true_north_offset_deg(model)
        except Exception:
            space_rot = None

    geom = {}
    all_centroids = []
    wall_bounds = []
    opening_bounds = {}
    for rel in boundaries:
        el = getattr(rel, "RelatedBuildingElement", None)
        if el is None:
            continue
        if np is not None:
            try:
                g = _boundary_geometry(rel, np, placement, unit_scale)
            except Exception:
                g = None
            if g is not None:
                geom[rel.id()] = g
                all_centroids.append(g[1])
        if el.is_a("IfcWall"):
            if _boundary_is_external(rel) or _is_external_wall(el, ue):
                wall_bounds.append((el, rel))
        elif el.is_a("IfcWindow") or el.is_a("IfcDoor"):
            gid = el.GlobalId
            if gid not in opening_bounds or _boundary_is_external(rel):
                opening_bounds[gid] = (el, rel)

    center_local = np.mean(np.array(all_centroids), axis=0) if all_centroids else None
    have_geom = space_rot is not None and center_local is not None

    def orient_of(rel):
        g = geom.get(rel.id()) if rel is not None else None
        if g is None or not have_geom:
            return None, None
        return _orientation(g[2], g[1], center_local, space_rot, tn_offset, np)

    ext_wall_ids = {el.GlobalId for el, _ in wall_bounds}

    wall_gid_count = {}
    for _el, _rel in wall_bounds:
        if (getattr(_rel, "InternalOrExternalBoundary", None) or "").upper() == "INTERNAL":
            continue
        wall_gid_count[_el.GlobalId] = wall_gid_count.get(_el.GlobalId, 0) + 1

    wall_area_geom = 0.0
    walls_with_geom = 0
    for el, rel in wall_bounds:
        g = geom.get(rel.id())
        if g is None:
            continue
        # Skip boundaries explicitly marked INTERNAL.  Some IFC exporters
        # create both an EXTERNAL and an INTERNAL boundary for the same
        # exterior wall in the same space; counting both would double the
        # wall area.  The EXTERNAL boundary already covers the surface.
        if (getattr(rel, "InternalOrExternalBoundary", None) or "").upper() == "INTERNAL":
            continue
        walls_with_geom += 1
        bnd = g[0]
        area = bnd
        if wall_gid_count.get(el.GlobalId, 0) == 1:
            gross = _wall_gross_area(el, ue)
            if (gross is not None and bnd > 0
                    and gross >= bnd
                    and (gross - bnd) / bnd < 0.20):
                area = gross
        wall_area_geom += area
        _, card = orient_of(rel)
        if card:
            out["orient"][card]["wall"] += area

    if walls_with_geom > 0:
        out["total_wall_area"] = wall_area_geom
        out["wall_area_source"] = "boundary geometry (space-facing surface)"
    elif wall_bounds:
        seen = set()
        total = 0.0
        for el, _ in wall_bounds:
            if el.GlobalId in seen:
                continue
            seen.add(el.GlobalId)
            a, _src = _wall_quantity_area(el, ue)
            if a:
                total += a
        out["total_wall_area"] = total
        out["wall_area_source"] = "element quantity (whole wall - may exceed space)"
        out["notes"].append(
            "No boundary connection geometry; wall area is the whole wall and "
            "may exceed the part bounding this space."
        )

    def counts(el, rel):
        ext = _is_external_opening(el, ue)
        if ext is True:
            return True
        if ext is False:
            return False
        host_wall = _opening_host_wall(el, model)
        return _boundary_is_external(rel) or (
            host_wall is not None
            and getattr(host_wall, "GlobalId", None) in ext_wall_ids
        )

    jobs = []
    used_fallback = False
    if opening_bounds:
        for gid, (el, rel) in opening_bounds.items():
            if counts(el, rel):
                jobs.append((el, rel, rel))
        if not jobs:
            out["notes"].append(
                f"{len(opening_bounds)} opening boundary(ies) found but all excluded "
                "(none classified as external). Falling back to wall-traversal."
            )

    # Count distinct spaces per opening across the whole model.
    # Used in the fallback below (restrict_to_space check) and later for the
    # spanning-window area correction.  Must be computed before the fallback.
    _opening_n_spaces: dict = {}
    try:
        for _bnd in model.by_type("IfcRelSpaceBoundary"):
            _bel = getattr(_bnd, "RelatedBuildingElement", None)
            _bsp = getattr(_bnd, "RelatingSpace", None)
            if (_bel is not None and _bsp is not None
                    and (_bel.is_a("IfcWindow") or _bel.is_a("IfcDoor"))):
                _sid = getattr(_bsp, "GlobalId", str(id(_bsp)))
                _opening_n_spaces.setdefault(_bel.GlobalId, set()).add(_sid)
    except Exception:
        pass
    _opening_n_spaces = {gid: len(s) for gid, s in _opening_n_spaces.items()}

    if not jobs and wall_bounds:
        used_fallback = True
        for wall_el, rel in wall_bounds:
            # Only traverse walls that face the exterior directly from this
            # space (InternalOrExternalBoundary starts with "EXTERNAL").
            # Walls classified as INTERNAL bound an adjacent interior zone
            # from this space's side — their windows/doors belong to that zone.
            if not _boundary_is_external(rel):
                continue
            for op in _wall_openings(wall_el):
                if _is_external_opening(op, ue) is False:
                    continue
                # Skip openings already evaluated by the primary path.
                # If counts() accepted them, jobs would not be empty and we
                # would not be here.  If counts() rejected them (e.g. an
                # interior door whose host wall happens to be on an exterior
                # face of this space), respect that decision.
                if op.GlobalId in opening_bounds:
                    continue
                jobs.append((op, None, rel))

    # Second-tier fallback: wall-traversal found nothing AND opening_bounds
    # has openings that counts() rejected due to incomplete data (no IsExternal
    # pset, missing void relationship).  Include only those whose IFC space
    # boundary is not explicitly INTERNAL — an INTERNAL boundary means the
    # opening faces an adjacent interior zone, not the exterior.
    if not jobs and opening_bounds:
        for gid, (el, rel) in opening_bounds.items():
            ext = _is_external_opening(el, ue)
            if ext is True:
                jobs.append((el, rel, rel))
            elif ext is None:
                flag = (getattr(rel, "InternalOrExternalBoundary", None) or "").upper()
                if not flag.startswith("INTERNAL"):
                    jobs.append((el, rel, rel))

    # Build wall-boundary-geometry lookup for spanning-window clipping below.
    _wall_geom_lookup: dict = {}
    for _we, _wr in wall_bounds:
        _wg = geom.get(_wr.id())
        if _wg is not None:
            _wall_geom_lookup[_we.GlobalId] = _wg

    total_opening_area = 0.0
    frame_gross = 0.0
    frame_glass = 0.0
    has_any_frame_data = False
    openings_without_area = 0
    seen_op = set()
    for el, geom_rel, orient_rel in jobs:
        if el.GlobalId in seen_op:
            continue
        seen_op.add(el.GlobalId)
        kind = "Door" if el.is_a("IfcDoor") else "Window"

        area = None
        if geom_rel is not None and geom.get(geom_rel.id()) is not None:
            area = geom[geom_rel.id()][0]
        elem_area = _opening_quantity_area(el, ue, unit_scale)
        if area is None:
            area = elem_area

        # Spanning-window correction ----------------------------------------
        # Trigger: boundary geometry area ≈ element area (ratio > 0.99),
        # meaning the IFC boundary polygon was not clipped to this space.
        if (area is not None and elem_area is not None
                and elem_area > 0 and area / elem_area > 0.99):
            corrected = None

            # Primary: clip window polygon against host-wall boundary polygon.
            win_g = geom.get(geom_rel.id()) if geom_rel is not None else None
            if (win_g is not None and win_g[3] is not None
                    and len(win_g[3]) >= 3 and np is not None):
                host_wall = _opening_host_wall(el, model)
                if host_wall is not None:
                    wall_g = _wall_geom_lookup.get(host_wall.GlobalId)
                    if (wall_g is not None and wall_g[3] is not None
                            and len(wall_g[3]) >= 3):
                        raw, _ncx = _polygon_intersection_area_3d(
                            wall_g[3], win_g[3], wall_g[2], np)
                        if _ncx:
                            out.setdefault("non_convex_walls", set()).add(
                                host_wall.Name or host_wall.GlobalId)
                        if raw is not None and raw > 0:
                            clipped_m2 = raw * unit_scale * unit_scale
                            if clipped_m2 < area * 0.99:
                                corrected = clipped_m2

            # Fallback: equal share across all spaces this opening bounds.
            if corrected is None:
                n_sp = _opening_n_spaces.get(el.GlobalId, 1)
                if n_sp > 1:
                    corrected = elem_area / n_sp

            if corrected is not None:
                area = corrected
        # -------------------------------------------------------------------
        az, card = orient_of(orient_rel)
        if area is None:
            openings_without_area += 1
        else:
            if card:
                out["orient"][card]["opening"] += area
            # Decide whether to count this opening in the WFR totals.
            # Rules (in priority order):
            #  1. Orientation known → only count if this space has a wall in
            #     that direction (opening facing a direction with no wall is on
            #     an adjacent space's wall).
            #  2. Orientation unknown + geometry globally unavailable → count
            #     (numpy/placement absent; can't determine anything better).
            #  3. Orientation unknown + from wall traversal (geom_rel is None)
            #     + geometry available → the wall has no boundary geometry so
            #     we cannot confirm it faces this space; skip to avoid counting
            #     openings on perpendicular or projecting walls.
            #  4. Orientation unknown + from primary/second-tier path → count
            #     conservatively (e.g. skylights with no horizontal component).
            from_wall_traversal = (geom_rel is None)
            if card is not None:
                count_it = out["orient"][card]["wall"] > 0.0
            elif not have_geom:
                count_it = True
            elif from_wall_traversal:
                count_it = False
            else:
                count_it = True
            if count_it:
                total_opening_area += area
                if kind == "Door":
                    out["door_area"] += area
                else:
                    out["window_area"] += area
                gf, had_data = _opening_glass_fraction(el, ue, unit_scale)
                frame_gross += area
                frame_glass += area * gf
                if had_data:
                    has_any_frame_data = True
        gf_store, had_store = _opening_glass_fraction(el, ue, unit_scale) if area is not None else (1.0, False)
        out["openings"].append({
            "name": el.Name or f"({kind.lower()})",
            "kind": kind,
            "area": area if area is not None else 0.0,
            "has_area": area is not None,
            "azimuth": az,
            "cardinal": card,
            "glass_fraction": gf_store,
            "has_frame_data": had_store,
        })

    out["total_opening_area"] = total_opening_area
    out["frame_fraction"] = (1.0 - frame_glass / frame_gross) if frame_gross > 0 else 0.0
    out["has_frame_data"] = has_any_frame_data
    out["ext_wall_count"] = len(ext_wall_ids)

    if out["total_wall_area"] > 0.0:
        out["wwr"] = total_opening_area / out["total_wall_area"]
    elif wall_bounds:
        out["notes"].append("Exterior walls found but wall area is 0; ratio unavailable.")

    for c in CARDINALS:
        wa = out["orient"][c]["wall"]
        out["orient"][c]["wwr"] = (out["orient"][c]["opening"] / wa) if wa > 0.0 else None

    if openings_without_area:
        out["notes"].append(f"{openings_without_area} opening(s) had no usable area.")
    if used_fallback:
        out["notes"].append(
            "No opening-level space boundaries; openings taken from wall openings "
            "and may include ones facing other spaces."
        )
    if not have_geom:
        out["notes"].append("Orientation unavailable (no numpy/placement or no geometry).")
    elif abs(tn_offset) > 1e-6:
        out["notes"].append(f"Azimuth corrected for True North ({tn_offset:.1f} deg).")

    return out


# --------------------------------------------------------------------------- #
# Zones and walls
# --------------------------------------------------------------------------- #

def _ifc_wall_thickness(wall, ue, unit_scale=1.0):
    """Return wall thickness in metres from IFC data, or None if not found.

    Lookup order:
    1. IFC quantity sets (Qto_WallBaseQuantities Width / Thickness).
    2. Pset_WallCommon.Thickness.
    The Blender bounding-box fallback lives in _get_wall_thickness (section 6).
    """
    qtos = ue.get_psets(wall, qtos_only=True) or {}
    for qset in qtos.values():
        for name in ("Width", "Thickness"):
            val = qset.get(name)
            if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
                return float(val) * unit_scale
    try:
        pset = ue.get_pset(wall, "Pset_WallCommon") or {}
        val = pset.get("Thickness")
        if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
            return float(val) * unit_scale
    except Exception:
        pass
    return None


def _check_zone_connectivity(model, zone_groups):
    """Superseded: connectivity is now resolved in _build_zone_groups.

    Each zone_group entry is already a single connected component, so this
    function always returns an empty list and is kept only for API compatibility.
    """
    return []


def _remove_existing_bem_zones(model):
    """Delete any IfcZone entities previously created by this tool."""
    for zone in list(model.by_type("IfcZone")):
        if (getattr(zone, "Description", None) or "") == _BEM_ZONE_TAG:
            for rel in list(model.by_type("IfcRelAssignsToGroup")):
                if getattr(rel, "RelatingGroup", None) == zone:
                    model.remove(rel)
            model.remove(zone)


# --------------------------------------------------------------------------- #
# IFC writing (fills in missing values only, never overwrites)
# --------------------------------------------------------------------------- #
# *api* is ifcopenshell.api.pset (passed in so the logic can be tested without
# IfcOpenShell).  Every written value is recorded in _SOURCE_PSET on the same
# entity, which is what _remove_filled_props uses to undo it exactly.

_U_PSET_BY_CLASS = (
    ("IfcWindow", "Pset_WindowCommon"),   ("IfcWindowType", "Pset_WindowCommon"),
    ("IfcDoor", "Pset_DoorCommon"),       ("IfcDoorType", "Pset_DoorCommon"),
    ("IfcWall", "Pset_WallCommon"),       ("IfcWallType", "Pset_WallCommon"),
    ("IfcRoof", "Pset_RoofCommon"),       ("IfcRoofType", "Pset_RoofCommon"),
    ("IfcSlab", "Pset_SlabCommon"),       ("IfcSlabType", "Pset_SlabCommon"),
    ("IfcCovering", "Pset_CoveringCommon"), ("IfcCoveringType", "Pset_CoveringCommon"),
)


def _u_pset_name(entity):
    """Standard property set holding ThermalTransmittance for this element or type."""
    for cls, pset in _U_PSET_BY_CLASS:
        if entity.is_a(cls):
            return pset
    return None


def _fill_psets(entity, values):
    """Map {field: value} to {pset name: {property: value}} for *entity*.
    Fields without a property set for this entity are left out."""
    out = {}
    for field, value in values.items():
        _label, _unit, pset, prop, _lo, _hi = _FILL_FIELDS[field]
        if field == "u":
            pset = _u_pset_name(entity)
        if pset:
            out.setdefault(pset, {})[prop] = value
    return out


def _own_pset(ue, entity, name):
    """The entity's own property set *name* as a dict with "id", not inherited
    from its type.  None if it has none."""
    return ue.get_pset(entity, name, should_inherit=False) or None


def _fill_missing_props(model, ue, api, entity, pset_name, values, sources):
    """Write {property: value} into *pset_name* on *entity*, skipping every
    property that already has a value.  The source of each written property
    (sources[property]) is recorded in _SOURCE_PSET.  Returns the written names."""
    existing = _own_pset(ue, entity, pset_name) or {}
    todo = {p: float(v) for p, v in values.items() if existing.get(p) is None}
    if not todo:
        return []
    pset = model.by_id(existing["id"]) if existing.get("id") \
        else api.add_pset(model, product=entity, name=pset_name)
    api.edit_pset(model, pset=pset, properties=todo)

    src = _own_pset(ue, entity, _SOURCE_PSET) or {}
    src_pset = model.by_id(src["id"]) if src.get("id") \
        else api.add_pset(model, product=entity, name=_SOURCE_PSET)
    api.edit_pset(model, pset=src_pset,
                  properties={f"{pset_name}.{p}": sources.get(p, "user") for p in todo})
    return sorted(todo)


def _remove_filled_props(model, ue, api, entity):
    """Remove every value the add-on filled into *entity* (as recorded in
    _SOURCE_PSET), then the record itself.  Returns the number of values removed."""
    src = _own_pset(ue, entity, _SOURCE_PSET)
    if not src:
        return 0
    remove_pset = getattr(api, "remove_pset", None)

    def drop_if_empty(pset_name):
        """Remove a property set the add-on emptied (e.g. one it created itself)."""
        data = _own_pset(ue, entity, pset_name)
        if data and set(data) <= {"id"} and remove_pset is not None:
            try:
                remove_pset(model, product=entity, pset=model.by_id(data["id"]))
            except Exception:
                pass   # an empty property set is harmless

    removed = 0
    touched = set()
    for key in src:
        if key == "id" or "." not in key:
            continue
        pset_name, prop = key.split(".", 1)
        data = _own_pset(ue, entity, pset_name)
        if data and data.get(prop) is not None:
            api.edit_pset(model, pset=model.by_id(data["id"]), properties={prop: None})
            removed += 1
            touched.add(pset_name)
    api.edit_pset(model, pset=model.by_id(src["id"]),
                  properties={k: None for k in src if k != "id"})
    for pset_name in touched | {_SOURCE_PSET}:
        drop_if_empty(pset_name)
    return removed


def _site_coordinates(model):
    """(latitude, longitude) in decimal degrees of the first IfcSite, or None."""
    for site in model.by_type("IfcSite"):
        lat = _dms_to_deg(getattr(site, "RefLatitude", None))
        lon = _dms_to_deg(getattr(site, "RefLongitude", None))
        if lat is not None and lon is not None:
            return lat, lon
    return None


def _bem_zones(model):
    """IfcZones created by Transform into Zones."""
    return [z for z in model.by_type("IfcZone")
            if (getattr(z, "Description", None) or "") == _BEM_ZONE_TAG]


def _zone_members(zone):
    """IfcSpaces assigned to *zone*."""
    out = []
    for rel in (getattr(zone, "IsGroupedBy", None) or []):
        out.extend(o for o in (getattr(rel, "RelatedObjects", None) or []) if o.is_a("IfcSpace"))
    return out


def _set_own_pset(model, ue, api, entity, pset_name, props):
    """Create or update a property set the add-on owns (on its own zones or on
    the site's climate record).  Unlike _fill_missing_props this overwrites, and
    a value of None removes the property."""
    existing = _own_pset(ue, entity, pset_name)
    pset = model.by_id(existing["id"]) if existing \
        else api.add_pset(model, product=entity, name=pset_name)
    api.edit_pset(model, pset=pset, properties=props)


def _profile_pset_values(name, profile, condition, source, assignment="chosen"):
    """Property sets written to a BEM zone for a usage profile:
    {pset name: {property: value}}.  Setpoints follow the zone's condition.
    *assignment* is "chosen" (by the user) or "suggested" (by name matching)."""
    heating = _zone_heating_setpoint(profile, condition)
    cooling = profile.get("cooling_setpoint")
    return {
        _PROFILE_PSET: {
            "ProfileName": name, "Source": source, "Assignment": assignment,
            "ThermalCondition": condition,
            "HeatingSetpoint": heating, "CoolingSetpoint": cooling,
            "OccupancyStart": profile.get("occupancy_start"),
            "OccupancyEnd": profile.get("occupancy_end"),
            "OccupancyDays": profile.get("occupancy_days"),
            "PeopleGain": profile.get("people_gain"),
            "EquipmentGain": profile.get("equipment_gain"),
            "LightingGain": profile.get("lighting_gain"),
            "AirChangeRate": profile.get("air_change_rate"),
        },
        "Pset_SpaceThermalRequirements": {
            "SpaceTemperatureWinterMin": heating,
            "SpaceTemperatureSummerMax": cooling,
        },
    }


def _climate_pset_values(climate, file_name):
    """BIMtoBEM_Climate record written to the IfcSite."""
    return {"WeatherFile": file_name, "Station": climate["city"],
            "Country": climate["country"], "WMO": climate["wmo"],
            "Latitude": climate["latitude"], "Longitude": climate["longitude"],
            "TimeZone": climate["time_zone"], "Elevation": climate["elevation"]}


def _entities_with_filled_props(model):
    """Materials, elements and types that may carry a _SOURCE_PSET record."""
    classes = ["IfcMaterial"] + [cls for cls, _pset in _U_PSET_BY_CLASS]
    seen = set()
    for cls in classes:
        try:
            entities = model.by_type(cls)
        except Exception:
            continue
        for e in entities:
            if e.id() not in seen:
                seen.add(e.id())
                yield e


# =========================================================================== #
#  4  BEM READINESS CHECK
#  Requirements of the exporters and the checks built from them (milestone 1).
# =========================================================================== #


# --------------------------------------------------------------------------- #
# Requirements registry
# --------------------------------------------------------------------------- #
# Each exporter lists the data it needs.  The readiness check turns every
# requirement into findings, and the exporter reads the same list, so the
# check and the export cannot drift apart.
#
# severity: "error"   - export is impossible without it
#           "warning" - a default value will be used instead
#           "info"    - noted only

_SEVERITIES = ("error", "warning", "info")


def _requirement(rid, area, severity, text, fix=""):
    """Build one requirement entry.  *text* states what must be true, *fix*
    tells the user how to get there."""
    if severity not in _SEVERITIES:
        raise ValueError(f"unknown severity {severity!r}")
    return {"id": rid, "area": area, "severity": severity, "text": text, "fix": fix}


_REQUIREMENTS = {
    "energyplus": [
        # -- model ------------------------------------------------------------
        _requirement("spaces_listed", "model", "error",
                     "At least one space is in the room list",
                     "Room Selector: Make Spaces Available, select spaces, Add Selected Spaces."),
        _requirement("ifc_schema", "model", "warning",
                     "The model uses IFC4 or later",
                     "Re-export from the authoring tool as IFC4 (IFC2x3 stores material "
                     "properties and space boundaries differently)."),
        # -- space boundaries --------------------------------------------------
        _requirement("space_boundaries", "space boundaries", "error",
                     "Every space has space boundaries (IfcRelSpaceBoundary)",
                     "Export space boundaries from the authoring tool, or generate them in "
                     "Bonsai (Add Boundary with the space selected)."),
        _requirement("boundary_geometry", "space boundaries", "error",
                     "Every space boundary has readable surface geometry",
                     "Re-export with space boundary geometry, or regenerate the boundaries in Bonsai."),
        _requirement("boundary_side", "space boundaries", "warning",
                     "Every space boundary is marked internal or external",
                     "Set InternalOrExternalBoundary on the boundaries; otherwise the wall's "
                     "IsExternal property decides."),
        _requirement("second_level", "space boundaries", "info",
                     "Spaces have second-level space boundaries",
                     "Needed later to connect zones to each other (milestone 4b); first-level "
                     "boundaries are enough for single-room simulation."),
        # -- constructions -----------------------------------------------------
        _requirement("envelope_construction", "constructions", "warning",
                     "Every envelope element has a U-value or a material layer set",
                     "Add Pset_*Common.ThermalTransmittance or a layer set; otherwise the "
                     "default U-value from the U-Value Calculator is used."),
        _requirement("layer_thickness", "constructions", "warning",
                     "Every material layer has a thickness",
                     "Set LayerThickness in the element's (or type's) layer set."),
        _requirement("material_lambda", "constructions", "warning",
                     "Every envelope material has a thermal conductivity λ",
                     "Add Pset_MaterialThermal.ThermalConductivity to the material."),
        _requirement("material_density", "constructions", "warning",
                     "Every envelope material has a density ρ (thermal mass)",
                     "Add Pset_MaterialCommon.MassDensity to the material."),
        _requirement("material_heat_capacity", "constructions", "warning",
                     "Every envelope material has a specific heat capacity c (thermal mass)",
                     "Add Pset_MaterialThermal.SpecificHeatCapacity to the material."),
        _requirement("window_u", "constructions", "warning",
                     "Every external window and door has a U-value",
                     "Add Pset_WindowCommon / Pset_DoorCommon.ThermalTransmittance; otherwise "
                     "the default U-value is used."),
        _requirement("window_g", "constructions", "warning",
                     "Every external window has a g-value",
                     "Add Pset_DoorWindowGlazingType.SolarHeatGainTransmittance; otherwise the "
                     "project g-value from the overheating panel is used."),
        # -- zoning ------------------------------------------------------------
        _requirement("zone_assignment", "zoning", "warning",
                     "Every space belongs to a BIM-to-BEM zone",
                     "Space Transformation: Transform into Zones."),
        # -- usage -------------------------------------------------------------
        _requirement("zone_profile", "usage", "warning",
                     "Every BIM-to-BEM zone has a usage profile in the IFC",
                     "Climate & Usage: choose profiles, then Write Climate & Profiles to IFC."),
        # -- climate -----------------------------------------------------------
        _requirement("climate_file", "climate", "error",
                     "A readable EPW weather file is chosen",
                     "Climate & Usage: choose an EPW file (e.g. from climate.onebuilding.org "
                     "or converted from a DWD test reference year)."),
        _requirement("climate_location", "climate", "warning",
                     "The weather station lies near the building site",
                     "Choose a station within about 50 km, or set the site's coordinates "
                     "(IfcSite RefLatitude / RefLongitude) so the distance can be checked."),
    ],
}

_CLIMATE_MAX_DISTANCE_KM = 50.0


def _requirements_for(exporter):
    """All requirements of *exporter* (copy, safe to modify)."""
    return [dict(r) for r in _REQUIREMENTS.get(exporter, [])]


# --------------------------------------------------------------------------- #
# Checks (one per requirement id)
# --------------------------------------------------------------------------- #
# A check gets the context dict built by the caller:
#   model, ue (ifcopenshell.util.element), spaces (list of IfcSpace),
#   unit_scale, np, placement (may be None if NumPy is missing),
#   climate (parsed EPW location dict, or None)
# and returns a list of problems: {"subject": str, "guids": [str], "message": str}.
# An empty list means the requirement is met.

_CHECKS = {}


def _check(rid):
    def register_check(func):
        _CHECKS[rid] = func
        return func
    return register_check


def _problem(subject, guids, message):
    return {"subject": subject, "guids": list(guids), "message": message}


def _envelope_by_kind(ctx):
    """Unique envelope elements of all listed spaces: {GlobalId: (element, kind)}."""
    if "_envelope" not in ctx:
        found = {}
        for space in ctx["spaces"]:
            for el, _rel, kind in _space_envelope_elements(space, ctx["ue"]):
                found.setdefault(el.GlobalId, (el, kind))
        ctx["_envelope"] = found
    return ctx["_envelope"]


def _envelope_materials(ctx):
    """Materials in the layer sets of envelope elements:
    {material id: (material, [GlobalIds of elements using it])}."""
    if "_materials" not in ctx:
        mats = {}
        for gid, (el, _kind) in _envelope_by_kind(ctx).items():
            layer_set = _element_layer_set(el, ctx["ue"])
            for layer in (getattr(layer_set, "MaterialLayers", None) or []):
                mat = getattr(layer, "Material", None)
                if mat is not None:
                    entry = mats.setdefault(mat.id(), (mat, []))
                    if gid not in entry[1]:
                        entry[1].append(gid)
        ctx["_materials"] = mats
    return ctx["_materials"]


def _space_label(space):
    name = getattr(space, "Name", None) or "(unnamed)"
    long_name = getattr(space, "LongName", None)
    return f"{name} – {long_name}" if long_name and long_name != name else name


def _boundaries(space):
    return [r for r in (getattr(space, "BoundedBy", None) or [])
            if r.is_a("IfcRelSpaceBoundary")]


@_check("spaces_listed")
def _check_spaces_listed(ctx):
    return [] if ctx["spaces"] else [_problem("Room list", [], "No spaces in the room list.")]


@_check("ifc_schema")
def _check_ifc_schema(ctx):
    schema = getattr(ctx["model"], "schema", "") or ""
    if schema.upper().startswith("IFC4"):
        return []
    return [_problem("Model", [], f"Schema is {schema or 'unknown'}.")]


@_check("space_boundaries")
def _check_space_boundaries(ctx):
    return [_problem(_space_label(s), [s.GlobalId], "Space has no space boundaries.")
            for s in ctx["spaces"] if not _boundaries(s)]


@_check("boundary_geometry")
def _check_boundary_geometry(ctx):
    if ctx.get("np") is None:
        return [_problem("Model", [], "NumPy is not available; geometry could not be checked.")]
    out = []
    for s in ctx["spaces"]:
        rels = _boundaries(s)
        bad = [r for r in rels
               if _boundary_geometry(r, ctx["np"], ctx["placement"], ctx["unit_scale"]) is None]
        if bad:
            out.append(_problem(_space_label(s), [s.GlobalId],
                                f"{len(bad)} of {len(rels)} boundaries have no readable geometry."))
    return out


@_check("boundary_side")
def _check_boundary_side(ctx):
    out = []
    for s in ctx["spaces"]:
        rels = _boundaries(s)
        unset = [r for r in rels
                 if (getattr(r, "InternalOrExternalBoundary", None) or "NOTDEFINED") == "NOTDEFINED"]
        if unset:
            out.append(_problem(_space_label(s), [s.GlobalId],
                                f"{len(unset)} of {len(rels)} boundaries are not marked internal/external."))
    return out


def _is_second_level(rel):
    try:
        if rel.is_a("IfcRelSpaceBoundary2ndLevel"):
            return True
    except Exception:
        pass
    return "2nd" in (getattr(rel, "Name", None) or "")


@_check("second_level")
def _check_second_level(ctx):
    missing = [s for s in ctx["spaces"]
               if _boundaries(s) and not any(_is_second_level(r) for r in _boundaries(s))]
    if not missing:
        return []
    return [_problem("Spaces", [s.GlobalId for s in missing],
                     f"{len(missing)} of {len(ctx['spaces'])} spaces have only first-level boundaries.")]


@_check("envelope_construction")
def _check_envelope_construction(ctx):
    out = []
    for gid, (el, kind) in _envelope_by_kind(ctx).items():
        if kind in ("Window", "Door"):
            continue                      # covered by window_u
        if _u_from_pset(el, ctx["ue"], kind) is None and _element_layer_set(el, ctx["ue"]) is None:
            out.append(_problem(getattr(el, "Name", None) or kind, [gid],
                                f"{kind} has neither a U-value nor a layer set."))
    return out


@_check("layer_thickness")
def _check_layer_thickness(ctx):
    out = []
    for gid, (el, kind) in _envelope_by_kind(ctx).items():
        layer_set = _element_layer_set(el, ctx["ue"])
        layers = getattr(layer_set, "MaterialLayers", None) or []
        missing = [l for l in layers if getattr(l, "LayerThickness", None) is None]
        if missing:
            out.append(_problem(getattr(el, "Name", None) or kind, [gid],
                                f"{len(missing)} of {len(layers)} layers have no thickness."))
    return out


def _material_check(prop, label):
    def check(ctx):
        out = []
        for mat, gids in _envelope_materials(ctx).values():
            if _material_thermal_props(mat, ctx["ue"])[prop] is None:
                name = getattr(mat, "Name", None) or "(unnamed material)"
                out.append(_problem(name, gids,
                                    f"No {label}; used in {len(gids)} envelope element(s)."))
        return out
    return check


_CHECKS["material_lambda"] = _material_check("lambda", "thermal conductivity λ")
_CHECKS["material_density"] = _material_check("density", "density ρ")
_CHECKS["material_heat_capacity"] = _material_check("heat_capacity", "specific heat capacity c")


@_check("window_u")
def _check_window_u(ctx):
    return [_problem(getattr(el, "Name", None) or kind, [gid], f"{kind} has no U-value.")
            for gid, (el, kind) in _envelope_by_kind(ctx).items()
            if kind in ("Window", "Door") and _u_from_pset(el, ctx["ue"], kind) is None]


@_check("window_g")
def _check_window_g(ctx):
    return [_problem(getattr(el, "Name", None) or kind, [gid], "Window has no g-value.")
            for gid, (el, kind) in _envelope_by_kind(ctx).items()
            if kind == "Window" and _window_g_value(el, ctx["ue"]) is None]


def _in_bem_zone(space):
    for rel in (getattr(space, "HasAssignments", None) or []):
        if not rel.is_a("IfcRelAssignsToGroup"):
            continue
        group = getattr(rel, "RelatingGroup", None)
        if group is not None and group.is_a("IfcZone") \
                and (getattr(group, "Description", None) or "") == _BEM_ZONE_TAG:
            return True
    return False


@_check("zone_assignment")
def _check_zone_assignment(ctx):
    missing = [s for s in ctx["spaces"] if not _in_bem_zone(s)]
    if not missing:
        return []
    return [_problem("Spaces", [s.GlobalId for s in missing],
                     f"{len(missing)} of {len(ctx['spaces'])} spaces are not in a zone yet.")]


@_check("zone_profile")
def _check_zone_profile(ctx):
    out = []
    for zone in _bem_zones(ctx["model"]):
        if not ctx["ue"].get_pset(zone, _PROFILE_PSET):
            out.append(_problem(getattr(zone, "Name", None) or "Zone",
                                [s.GlobalId for s in _zone_members(zone)],
                                "Zone has no usage profile."))
    return out


@_check("climate_file")
def _check_climate_file(ctx):
    return [] if ctx.get("climate") else [_problem("Climate", [], "No readable EPW file chosen.")]


@_check("climate_location")
def _check_climate_location(ctx):
    climate = ctx.get("climate")
    if not climate:
        return []                         # reported by climate_file
    site = _site_coordinates(ctx["model"])
    if site is None:
        return [_problem("Site", [], "IfcSite has no coordinates; distance to the weather "
                                     f"station {climate['city']} cannot be checked.")]
    d = _distance_km(site[0], site[1], climate["latitude"], climate["longitude"])
    if d <= _CLIMATE_MAX_DISTANCE_KM:
        return []
    return [_problem(climate["city"], [], f"Weather station is {d:.0f} km from the site.")]


# --------------------------------------------------------------------------- #
# What can be filled in (milestone 2)
# --------------------------------------------------------------------------- #

def _fill_candidates(ctx):
    """Everything the check found missing that the user can fill in.

    Returns a list of dicts with
      category  "material" / "opening" (windows, doors) / "opaque" (walls, roofs, floors)
      target    entity the values are written to (material, element type, or the
                element itself when it has no type)
      name, kind, guids (elements affected), missing (list of _FILL_FIELDS keys)
    Elements sharing a type are grouped, so one value fills the whole type.
    """
    ue = ctx["ue"]
    out = []
    for mat, gids in _envelope_materials(ctx).values():
        props = _material_thermal_props(mat, ue)
        missing = [f for f in _MATERIAL_FIELDS if props[f] is None]
        if missing:
            out.append({"category": "material", "target": mat,
                        "name": getattr(mat, "Name", None) or "(unnamed material)",
                        "kind": "Material", "guids": list(gids), "missing": missing})

    groups = {}
    for gid, (el, kind) in _envelope_by_kind(ctx).items():
        missing = []
        if kind in ("Window", "Door"):
            category = "opening"
            if _u_from_pset(el, ue, kind) is None:
                missing.append("u")
            if kind == "Window" and _window_g_value(el, ue) is None:
                missing.append("g")
        else:
            category = "opaque"
            if _u_from_pset(el, ue, kind) is None and _element_layer_set(el, ue) is None:
                missing.append("u")
        if not missing:
            continue
        target = ue.get_type(el) or el
        entry = groups.get(target.id())
        if entry is None:
            entry = groups[target.id()] = {
                "category": category, "target": target,
                "name": getattr(target, "Name", None) or kind,
                "kind": kind, "guids": [], "missing": []}
        entry["guids"].append(gid)
        for m in missing:
            if m not in entry["missing"]:
                entry["missing"].append(m)
    out.extend(groups.values())
    return out


# --------------------------------------------------------------------------- #
# Running the check
# --------------------------------------------------------------------------- #

def _run_readiness_check(exporter, ctx):
    """Run every check of *exporter*.  Returns findings sorted by severity, then
    area; each finding is a requirement dict plus subject, guids and message.
    A check that crashes becomes an error finding instead of stopping the run."""
    findings = []
    for req in _requirements_for(exporter):
        check = _CHECKS[req["id"]]
        try:
            problems = check(ctx) if (ctx["spaces"] or req["id"] == "spaces_listed") else []
        except Exception as exc:          # report, don't hide
            problems = [_problem("Check failed", [], f"{type(exc).__name__}: {exc}")]
            req = dict(req, severity="error")
        for p in problems:
            findings.append(dict(req, **p))
    order = {s: i for i, s in enumerate(_SEVERITIES)}
    findings.sort(key=lambda f: (order[f["severity"]], f["area"], f["subject"]))
    return findings


def _findings_per_element(pairs):
    """Aggregate findings per element for colouring.
    *pairs* is an iterable of (severity, [GlobalIds]).  Returns
    {GlobalId: {"worst": severity, "count": number of findings}}."""
    rank = {s: i for i, s in enumerate(_SEVERITIES)}
    out = {}
    for severity, guids in pairs:
        for gid in guids:
            if not gid:
                continue
            entry = out.setdefault(gid, {"worst": severity, "count": 0})
            entry["count"] += 1
            if rank[severity] < rank[entry["worst"]]:
                entry["worst"] = severity
    return out


def _readiness_summary(findings):
    """Counts per severity and whether the export can go ahead (no errors)."""
    counts = {s: sum(1 for f in findings if f["severity"] == s) for s in _SEVERITIES}
    return counts, counts["error"] == 0


# =========================================================================== #
#  5  ENERGYPLUS
#  epJSON writer, simulation run and result reading (milestone 4).
#  Pure Python: no bpy, no IFC entities.  Section 6 resolves the IFC data into
#  plain dicts and starts the EnergyPlus process.
# =========================================================================== #


# --------------------------------------------------------------------------- #
# epJSON model of one room (milestone 4a)
# --------------------------------------------------------------------------- #
# Field names follow the EnergyPlus IDD (checked by tests/test_epjson.py against
# tests/data/epjson_fields.json, extracted from Energy+.idd of version 26.2).

_EP_ZONE = "Room"


def _hhmm(hour):
    h = int(hour)
    m = int(round((hour - h) * 60))
    return f"{h:02d}:{m:02d}"


def _compact_schedule(limits, days, intervals):
    """Schedule:Compact body.  *intervals* is a list of (until_hour, value) for
    the selected *days* ("all" / "weekdays"); other days get value 0."""
    data = [{"field": "Through: 12/31"},
            {"field": "For: AllDays" if days == "all" else "For: Weekdays"}]
    for until, value in intervals:
        data += [{"field": f"Until: {_hhmm(until)}"}, {"field": value}]
    if days != "all":
        data += [{"field": "For: AllOtherDays"}, {"field": "Until: 24:00"}, {"field": 0}]
    return {"schedule_type_limits_name": limits, "data": data}


def _on_between(start, end):
    """(until, value) intervals: 1 from *start* to *end* (hours), else 0."""
    if end - start <= 0:
        return [(24, 0)]
    out = []
    if start > 0:
        out.append((start, 0))
    out.append((end, 1))
    if end < 24:
        out.append((24, 0))
    return out


def _on_outside(start, end):
    """(until, value) intervals: 1 from *start* over midnight to *end* (e.g. 23-6)."""
    return [(end, 1), (start, 0), (24, 1)]


def _material_objects(layers):
    """epJSON Material / Material:NoMass objects for construction *layers*;
    returns (objects by type, names in order).  A layer without density or
    specific heat becomes a no-mass layer with R = d / λ."""
    objs = {"Material": {}, "Material:NoMass": {}}
    names = []
    for layer in layers:
        if layer.get("r_value") is not None:
            name = f"{layer['name']} R{layer['r_value']:.3f}"
            objs["Material:NoMass"][name] = {"roughness": "MediumRough",
                                             "thermal_resistance": layer["r_value"]}
        elif layer.get("density") and layer.get("specific_heat"):
            name = f"{layer['name']} {layer['thickness'] * 100:.1f}cm"
            objs["Material"][name] = {"roughness": "MediumRough",
                                      "thickness": layer["thickness"],
                                      "conductivity": layer["conductivity"],
                                      "density": layer["density"],
                                      "specific_heat": layer["specific_heat"]}
        else:
            r = layer["thickness"] / layer["conductivity"]
            name = f"{layer['name']} R{r:.3f}"
            objs["Material:NoMass"][name] = {"roughness": "MediumRough", "thermal_resistance": r}
        names.append(name)
    return objs, names


def _vertex_list(verts):
    return [{"vertex_x_coordinate": round(x, 4), "vertex_y_coordinate": round(y, 4),
             "vertex_z_coordinate": round(z, 4)} for x, y, z in verts]


def _epjson_room_model(room, constructions, profile, settings, climate):
    """Complete epJSON model of one room (zone "Room"); see _epjson_model."""
    zone = {"name": _EP_ZONE, "surfaces": room["surfaces"], "windows": room["windows"],
            "internal_mass": [], "profile": profile,
            "net_floor_area": room["net_floor_area"]}
    return _epjson_model([zone], constructions, settings, climate)


def _epjson_model(zones, constructions, settings, climate):
    """Complete epJSON model (dict) of one or more zones.

    zones:         [{"name", "surfaces", "windows", "internal_mass", "profile",
                     "net_floor_area", optional "gains_w"}]
                   surfaces: {"type", "verts", "boundary", "construction",
                              optional "name", "partner" (for boundary "Surface")}
                   windows:  {"type", "verts", "wall" (surface index), "construction"}
                   internal_mass: {"construction", "area"}
                   profile:  usage profile with "heating_setpoint" already set for
                             the zone's condition (None = free floating)
    constructions: {key: {"layers": [...]} | {"glazing": {"u", "g"}}}; layers as
                   {"name", "thickness", "conductivity", "density", "specific_heat"}
                   or {"name", "r_value"}, outside first
    settings:      {"version", "true_north", "night_ach", "day_ventilation", "fc",
                    "cooling"}; true_north (degrees, clockwise from +Y) rotates the
                   geometry, see _rotate_to_true_north; day_ventilation adds the
                   increased daytime air change; fc (< 1) adds movable sun shading;
                   cooling adds ideal cooling to the profile's cooling setpoint
    climate:       EPW location dict, optionally with "ground_temperatures"
    """
    single = len(zones) == 1

    def nm(zone, base):
        """Object name: plain for one zone (as in milestone 4a), else per zone."""
        return base if single else f"{zone} {base}"

    m = {
        "Version": {"Version 1": {"version_identifier": settings["version"]}},
        "SimulationControl": {"SimulationControl 1": {
            "do_zone_sizing_calculation": "No", "do_system_sizing_calculation": "No",
            "do_plant_sizing_calculation": "No", "run_simulation_for_sizing_periods": "No",
            "run_simulation_for_weather_file_run_periods": "Yes"}},
        "Building": {"BIM to BEM": {
            "north_axis": 0.0, "terrain": "Suburbs",
            "loads_convergence_tolerance_value": 0.04,
            "temperature_convergence_tolerance_value": 0.4,
            "solar_distribution": "FullExterior",
            "maximum_number_of_warmup_days": 25, "minimum_number_of_warmup_days": 6}},
        "Timestep": {"Timestep 1": {"number_of_timesteps_per_hour": 6}},
        "GlobalGeometryRules": {"GlobalGeometryRules 1": {
            "starting_vertex_position": "UpperLeftCorner",
            "vertex_entry_direction": "Counterclockwise", "coordinate_system": "World"}},
        "RunPeriod": {"Year": {
            "begin_month": 1, "begin_day_of_month": 1, "end_month": 12, "end_day_of_month": 31,
            "use_weather_file_holidays_and_special_days": "Yes",
            "use_weather_file_daylight_saving_period": "No",
            "apply_weekend_holiday_rule": "No",
            "use_weather_file_rain_indicators": "Yes", "use_weather_file_snow_indicators": "Yes"}},
        "Site:Location": {climate.get("city") or "Site": {
            "latitude": climate["latitude"], "longitude": climate["longitude"],
            "time_zone": climate["time_zone"], "elevation": climate["elevation"]}},
        "ScheduleTypeLimits": {
            "Fraction": {"lower_limit_value": 0, "upper_limit_value": 1, "numeric_type": "Continuous"},
            "Temperature": {"lower_limit_value": -60, "upper_limit_value": 200,
                            "numeric_type": "Continuous", "unit_type": "Temperature"},
            "Control Type": {"lower_limit_value": 0, "upper_limit_value": 4,
                             "numeric_type": "Discrete"}},
        "Schedule:Constant": {"Always On": {"schedule_type_limits_name": "Fraction",
                                            "hourly_value": 1}},
        "Schedule:Compact": {},
        "Zone": {},
        "Material": {}, "Material:NoMass": {}, "WindowMaterial:SimpleGlazingSystem": {},
        "Construction": {}, "BuildingSurface:Detailed": {}, "FenestrationSurface:Detailed": {},
        "InternalMass": {}, "ElectricEquipment": {}, "ZoneInfiltration:DesignFlowRate": {},
        "ZoneVentilation:DesignFlowRate": {}, "ThermostatSetpoint:SingleHeating": {},
        "ThermostatSetpoint:DualSetpoint": {}, "ZoneControl:Thermostat": {},
        "ZoneHVAC:IdealLoadsAirSystem": {}, "ZoneHVAC:EquipmentList": {},
        "ZoneHVAC:EquipmentConnections": {}, "WindowShadingControl": {},
        "Output:Variable": {},
        "Output:SQLite": {"Output:SQLite 1": {"option_type": "SimpleAndTabular"}},
        "Output:Table:SummaryReports": {"Output:Table:SummaryReports 1": {
            "reports": [{"report_name": "AllSummary"}]}},
    }

    ground = climate.get("ground_temperatures")
    if ground:
        months = ["january", "february", "march", "april", "may", "june", "july",
                  "august", "september", "october", "november", "december"]
        m["Site:GroundTemperature:BuildingSurface"] = {"Site:GroundTemperature:BuildingSurface 1": {
            f"{mo}_ground_temperature": t for mo, t in zip(months, ground)}}

    # -- constructions -----------------------------------------------------------
    fc = settings.get("fc")
    shading = fc is not None and fc < 0.999
    for key, c in constructions.items():
        if "glazing" in c:
            g = c["glazing"]
            m["WindowMaterial:SimpleGlazingSystem"][key] = {
                "u_factor": g["u"], "solar_heat_gain_coefficient": g["g"],
                "visible_transmittance": _GLAZING_VT}
            m["Construction"][key] = {"outside_layer": key}
            if shading:                                   # same glazing with g · F_C
                shaded = f"{key} shaded"
                m["WindowMaterial:SimpleGlazingSystem"][shaded] = {
                    "u_factor": g["u"], "solar_heat_gain_coefficient": round(g["g"] * fc, 4),
                    "visible_transmittance": round(_GLAZING_VT * fc, 4)}
                m["Construction"][shaded] = {"outside_layer": shaded}
            continue
        objs, names = _material_objects(c["layers"])
        for typ, entries in objs.items():
            m[typ].update(entries)
        con = {"outside_layer": names[0]}
        for i, n in enumerate(names[1:10], start=2):
            con[f"layer_{i}"] = n
        m["Construction"][key] = con

    # -- shared schedules ---------------------------------------------------------
    if settings.get("night_ach"):
        start, end = _NIGHT_VENT_HOURS
        m["Schedule:Compact"]["Night Ventilation"] = _compact_schedule(
            "Fraction", "all", _on_outside(start, end))
    if settings.get("day_ventilation"):
        start, end = _DAY_VENT_HOURS
        m["Schedule:Compact"]["Day Ventilation"] = _compact_schedule(
            "Fraction", "all", _on_between(start, end))
    north = settings.get("true_north", 0.0)
    cooling = settings.get("cooling", False)

    for zone in zones:
        zn, profile = zone["name"], zone["profile"]
        m["Zone"][zn] = {"direction_of_relative_north": 0, "multiplier": 1}

        # -- geometry (turned so that +Y is true north) ----------------------------
        surface_names = []
        for i, s in enumerate(zone["surfaces"]):
            name = s.get("name") or nm(zn, f"{s['type']} {i + 1}")
            surface_names.append(name)
            exposed = s["boundary"] == "Outdoors"
            verts = _rotate_to_true_north(s["verts"], north)
            entry = {
                "surface_type": s["type"], "construction_name": s["construction"],
                "zone_name": zn, "outside_boundary_condition": s["boundary"],
                "sun_exposure": "SunExposed" if exposed else "NoSun",
                "wind_exposure": "WindExposed" if exposed else "NoWind",
                "view_factor_to_ground": "Autocalculate",
                "number_of_vertices": len(verts), "vertices": _vertex_list(verts)}
            if s["boundary"] == "Surface":
                entry["outside_boundary_condition_object"] = s["partner"]
            m["BuildingSurface:Detailed"][name] = entry
        glazed_by_con = {}
        for j, w in enumerate(zone["windows"]):
            name = nm(zn, f"{w['type']} {j + 1}")
            entry = {"surface_type": w["type"], "construction_name": w["construction"],
                     "building_surface_name": surface_names[w["wall"]], "multiplier": 1,
                     "number_of_vertices": len(w["verts"])}
            for k, (x, y, z) in enumerate(_rotate_to_true_north(w["verts"], north), start=1):
                entry[f"vertex_{k}_x_coordinate"] = round(x, 4)
                entry[f"vertex_{k}_y_coordinate"] = round(y, 4)
                entry[f"vertex_{k}_z_coordinate"] = round(z, 4)
            m["FenestrationSurface:Detailed"][name] = entry
            if "glazing" in constructions.get(w["construction"], {}):
                glazed_by_con.setdefault(w["construction"], []).append(name)
        for k, im in enumerate(zone.get("internal_mass", []), start=1):
            m["InternalMass"][nm(zn, f"Internal Mass {k}")] = {
                "construction_name": im["construction"], "zone_or_zonelist_name": zn,
                "surface_area": round(im["area"], 3)}

        # -- movable sun shading: switch to g · F_C above the irradiance setpoint ----
        if shading:
            for seq, (con, names) in enumerate(sorted(glazed_by_con.items()), start=1):
                m["WindowShadingControl"][nm(zn, f"Sun Shading {seq}")] = {
                    "zone_name": zn, "shading_control_sequence_number": seq,
                    "shading_type": "SwitchableGlazing",
                    "construction_with_shading_name": f"{con} shaded",
                    "shading_control_type": "OnIfHighSolarOnWindow",
                    "setpoint": _SHADING_SETPOINT,
                    "shading_control_is_scheduled": "No", "glare_control_is_active": "No",
                    "multiple_surface_control_type": "Sequential",
                    "fenestration_surfaces": [{"fenestration_surface_name": n} for n in names]}

        # -- internal gains and air exchange -----------------------------------------
        occupancy = nm(zn, "Occupancy")
        m["Schedule:Compact"][occupancy] = _compact_schedule(
            "Fraction", profile.get("occupancy_days", "all"),
            _on_between(profile.get("occupancy_start", 0), profile.get("occupancy_end", 0)))
        gains_w = zone.get("gains_w")
        if gains_w is None:
            gains_w = sum((profile.get(k) or 0.0) for k in
                          ("people_gain", "equipment_gain", "lighting_gain")) * zone["net_floor_area"]
        if gains_w > 0:
            m["ElectricEquipment"][nm(zn, "Internal Gains")] = {
                "zone_or_zonelist_or_space_or_spacelist_name": zn,
                "schedule_name": occupancy, "design_level_calculation_method": "EquipmentLevel",
                "design_level": round(gains_w, 2),
                "fraction_latent": 0, "fraction_radiant": 0.3, "fraction_lost": 0}
        if profile.get("air_change_rate"):
            m["ZoneInfiltration:DesignFlowRate"][nm(zn, "Base Air Change")] = {
                "zone_or_zonelist_or_space_or_spacelist_name": zn,
                "schedule_name": "Always On",
                "design_flow_rate_calculation_method": "AirChanges/Hour",
                "air_changes_per_hour": profile["air_change_rate"],
                "constant_term_coefficient": 1, "temperature_term_coefficient": 0,
                "velocity_term_coefficient": 0, "velocity_squared_term_coefficient": 0}
        if settings.get("night_ach"):
            m["ZoneVentilation:DesignFlowRate"][nm(zn, "Night Ventilation")] = {
                "zone_or_zonelist_or_space_or_spacelist_name": zn,
                "schedule_name": "Night Ventilation",
                "design_flow_rate_calculation_method": "AirChanges/Hour",
                "air_changes_per_hour": settings["night_ach"], "ventilation_type": "Natural",
                "minimum_indoor_temperature": _NIGHT_VENT_MIN_TEMP, "delta_temperature": 0}
        if settings.get("day_ventilation"):
            m["ZoneVentilation:DesignFlowRate"][nm(zn, "Day Ventilation")] = {
                "zone_or_zonelist_or_space_or_spacelist_name": zn,
                "schedule_name": "Day Ventilation",
                "design_flow_rate_calculation_method": "AirChanges/Hour",
                "air_changes_per_hour": _DAY_VENT_ACH, "ventilation_type": "Natural",
                "minimum_indoor_temperature": _DAY_VENT_MIN_TEMP, "delta_temperature": 0}

        # -- ideal heating (and optionally cooling) ------------------------------------
        heating = profile.get("heating_setpoint")
        cool_sp = profile.get("cooling_setpoint") if cooling else None
        if heating is None:
            continue                                   # unheated: free floating
        m["Schedule:Constant"][nm(zn, "Heating Setpoint")] = {
            "schedule_type_limits_name": "Temperature", "hourly_value": heating}
        if cool_sp is not None:
            m["Schedule:Constant"][nm(zn, "Cooling Setpoint")] = {
                "schedule_type_limits_name": "Temperature", "hourly_value": cool_sp}
            m["Schedule:Constant"]["Dual Setpoint"] = {
                "schedule_type_limits_name": "Control Type", "hourly_value": 4}
            m["ThermostatSetpoint:DualSetpoint"][nm(zn, "Setpoints")] = {
                "heating_setpoint_temperature_schedule_name": nm(zn, "Heating Setpoint"),
                "cooling_setpoint_temperature_schedule_name": nm(zn, "Cooling Setpoint")}
            control = ("Dual Setpoint", "ThermostatSetpoint:DualSetpoint", nm(zn, "Setpoints"))
        else:
            m["Schedule:Constant"]["Heating Only"] = {
                "schedule_type_limits_name": "Control Type", "hourly_value": 1}
            m["ThermostatSetpoint:SingleHeating"][nm(zn, "Heating Setpoint")] = {
                "setpoint_temperature_schedule_name": nm(zn, "Heating Setpoint")}
            control = ("Heating Only", "ThermostatSetpoint:SingleHeating",
                       nm(zn, "Heating Setpoint"))
        m["ZoneControl:Thermostat"][f"{zn} Thermostat"] = {
            "zone_or_zonelist_name": zn, "control_type_schedule_name": control[0],
            "control_1_object_type": control[1], "control_1_name": control[2]}
        m["ZoneHVAC:IdealLoadsAirSystem"][f"{zn} Ideal Loads"] = {
            "zone_supply_air_node_name": f"{zn} Supply Node",
            "heating_limit": "NoLimit", "cooling_limit": "NoLimit",
            "dehumidification_control_type": "None", "humidification_control_type": "None"}
        m["ZoneHVAC:EquipmentList"][f"{zn} Equipment"] = {
            "load_distribution_scheme": "SequentialLoad",
            "equipment": [{"zone_equipment_object_type": "ZoneHVAC:IdealLoadsAirSystem",
                           "zone_equipment_name": f"{zn} Ideal Loads",
                           "zone_equipment_cooling_sequence": 1,
                           "zone_equipment_heating_or_no_load_sequence": 1}]}
        m["ZoneHVAC:EquipmentConnections"][f"{zn} Connections"] = {
            "zone_name": zn, "zone_conditioning_equipment_list_name": f"{zn} Equipment",
            "zone_air_inlet_node_or_nodelist_name": f"{zn} Supply Node",
            "zone_air_node_name": f"{zn} Air Node",
            "zone_return_air_node_or_nodelist_name": f"{zn} Return Node"}

    # -- outputs ---------------------------------------------------------------------
    for i, var in enumerate(("Zone Operative Temperature", "Zone Mean Air Temperature",
                             "Site Outdoor Air Drybulb Temperature",
                             "Zone Ideal Loads Supply Air Total Heating Energy",
                             "Zone Ideal Loads Supply Air Total Cooling Energy"), start=1):
        m["Output:Variable"][f"Output:Variable {i}"] = {
            "key_value": "*", "variable_name": var, "reporting_frequency": "Hourly"}

    return {k: v for k, v in m.items() if v}


def _layers_u(layers):
    """U-value [W/(m²K)] of a construction from its layers (R_si + R_se = 0.17)."""
    r = _UVAL_R_SI + _UVAL_R_SE
    for l in layers:
        r += l["r_value"] if l.get("r_value") is not None else l["thickness"] / l["conductivity"]
    return 1.0 / r


def _surface_area(verts):
    nx, ny, nz = _newell_normal(verts)
    return 0.5 * math.sqrt(nx * nx + ny * ny + nz * nz)


def _ua_breakdown(room, constructions):
    """Per surface to outdoors or ground: {"name", "boundary", "construction",
    "u", "area", "ua"}; windows replace wall area.  Adiabatic surfaces are left out."""
    rows, window_area = [], {}
    for j, w in enumerate(room["windows"]):
        a = _surface_area(w["verts"])
        window_area[w["wall"]] = window_area.get(w["wall"], 0.0) + a
        if room["surfaces"][w["wall"]]["boundary"] == "Adiabatic":
            continue
        c = constructions[w["construction"]]
        u = c["glazing"]["u"] if "glazing" in c else _layers_u(c["layers"])
        rows.append({"name": f"{w['type']} {j + 1}", "boundary": "Outdoors",
                     "construction": w["construction"], "u": u, "area": a, "ua": u * a})
    for i, s in enumerate(room["surfaces"]):
        if s["boundary"] == "Adiabatic":
            continue
        a = max(_surface_area(s["verts"]) - window_area.get(i, 0.0), 0.0)
        u = _layers_u(constructions[s["construction"]]["layers"])
        rows.append({"name": f"{s['type']} {i + 1}", "boundary": s["boundary"],
                     "construction": s["construction"], "u": u, "area": a, "ua": u * a})
    return rows


def _model_ua(room, constructions):
    """Transmission heat loss coefficient Σ U·A [W/K] of the model's surfaces to
    outdoors and ground (adiabatic ones excluded), windows replacing wall area.
    Comparable with H_T of the U-Value Calculator as a plausibility check."""
    return sum(r["ua"] for r in _ua_breakdown(room, constructions))


# --------------------------------------------------------------------------- #
# EnergyPlus results
# --------------------------------------------------------------------------- #

def _parse_eplus_err(text):
    """Summary of eplusout.err: (completed successfully, severe count, warning
    count, first severe/fatal messages)."""
    import re
    ok = "EnergyPlus Completed Successfully" in (text or "")
    severe = re.findall(r"\*\*\s+(?:Severe|Fatal)\s+\*\*\s*(.*)", text or "")
    warnings = len(re.findall(r"\*\*\s+Warning\s+\*\*", text or ""))
    return ok, len(severe), warnings, [s.strip() for s in severe[:5]]


_SQL_HOURLY = """
SELECT t.DayType, t.Hour, rd.Value
  FROM ReportData rd
  JOIN ReportDataDictionary rdd ON rd.ReportDataDictionaryIndex = rdd.ReportDataDictionaryIndex
  JOIN Time t ON rd.TimeIndex = t.TimeIndex
  JOIN EnvironmentPeriods ep ON t.EnvironmentPeriodIndex = ep.EnvironmentPeriodIndex
 WHERE ep.EnvironmentType = 3
   AND (t.WarmupFlag IS NULL OR t.WarmupFlag = 0)
   AND rdd.ReportingFrequency = 'Hourly'
   AND rdd.Name = ?
   AND upper(rdd.KeyValue) = upper(?)
 ORDER BY rd.TimeIndex
"""


def _read_hourly(sql_path, variable, key):
    """Hourly values of the weather-file run period: [(day_type, hour_end, value)]."""
    import sqlite3
    con = sqlite3.connect(sql_path)
    try:
        return [(d, int(h), float(v)) for d, h, v in con.execute(_SQL_HOURLY, (variable, key))]
    finally:
        con.close()


def _building_results(sql_path, zones_meta, theta_b, usage):
    """Per-zone results of a building simulation and building totals.
    *zones_meta*: [{"name", "net_floor_area"}].  Returns (rows, totals)."""
    rows = []
    for z in zones_meta:
        op = _read_hourly(sql_path, "Zone Operative Temperature", z["name"])
        kh, hours, t_max = _overheating_degree_hours(op, theta_b, usage)
        key = f"{z['name']} Ideal Loads"
        heat = sum(v for _d, _h, v in _read_hourly(
            sql_path, "Zone Ideal Loads Supply Air Total Heating Energy", key)) / 3.6e6
        cool = sum(v for _d, _h, v in _read_hourly(
            sql_path, "Zone Ideal Loads Supply Air Total Cooling Energy", key)) / 3.6e6
        a = z["net_floor_area"]
        rows.append({"name": z["name"], "net_floor_area": a,
                     "heating_kwh": heat, "cooling_kwh": cool,
                     "heating_kwh_m2": heat / a if a > 0 else 0.0,
                     "cooling_kwh_m2": cool / a if a > 0 else 0.0,
                     "overheating_kh": kh, "hours_above": hours,
                     "max_operative": t_max if t_max is not None else 0.0,
                     "n_hours": len(op)})
    area = sum(r["net_floor_area"] for r in rows)
    heat = sum(r["heating_kwh"] for r in rows)
    cool = sum(r["cooling_kwh"] for r in rows)
    totals = {"zones": len(rows), "net_floor_area": area, "heating_kwh": heat,
              "cooling_kwh": cool,
              "heating_kwh_m2": heat / area if area > 0 else 0.0,
              "cooling_kwh_m2": cool / area if area > 0 else 0.0,
              "max_overheating_kh": max((r["overheating_kh"] for r in rows), default=0.0),
              "max_operative": max((r["max_operative"] for r in rows), default=0.0)}
    return rows, totals


# --------------------------------------------------------------------------- #
# Hourly results: dataset, CSV and HTML report (milestone 4c)
# --------------------------------------------------------------------------- #

_SQL_HOURLY_TIME = """
SELECT t.Month, t.Day, t.Hour, t.DayType, rd.Value
  FROM ReportData rd
  JOIN ReportDataDictionary rdd ON rd.ReportDataDictionaryIndex = rdd.ReportDataDictionaryIndex
  JOIN Time t ON rd.TimeIndex = t.TimeIndex
  JOIN EnvironmentPeriods ep ON t.EnvironmentPeriodIndex = ep.EnvironmentPeriodIndex
 WHERE ep.EnvironmentType = 3
   AND (t.WarmupFlag IS NULL OR t.WarmupFlag = 0)
   AND rdd.ReportingFrequency = 'Hourly'
   AND rdd.Name = ?
   AND upper(rdd.KeyValue) = upper(?)
 ORDER BY rd.TimeIndex
"""


def _hourly_dataset(sql_path, zones, meta):
    """Hourly series of a finished run, compact enough to embed in a report.

    zones: [{"name", "net_floor_area", optional "kpi": {...}}]
    Returns {"meta", "time": {"m", "d", "h", "wd"}, "out": [°C],
             "zones": [{"name", "area", "kpi", "op": [°C], "heat": [Wh], "cool": [Wh]}]}
    """
    import sqlite3
    con = sqlite3.connect(sql_path)
    try:
        def series(variable, key):
            return list(con.execute(_SQL_HOURLY_TIME, (variable, key)))

        out_rows = series("Site Outdoor Air Drybulb Temperature", "Environment")
        time = {"m": [r[0] for r in out_rows], "d": [r[1] for r in out_rows],
                "h": [r[2] for r in out_rows],
                "wd": [1 if (r[3] or "").upper() in _WEEKDAYS else 0 for r in out_rows]}
        n = len(out_rows)
        data = {"meta": meta, "time": time,
                "out": [round(r[4], 1) for r in out_rows], "zones": []}
        for z in zones:
            op = [round(r[4], 1) for r in series("Zone Operative Temperature", z["name"])]
            key = f"{z['name']} Ideal Loads"

            def energy(var):
                vals = [round(r[4] / 3600.0) for r in series(var, key)]     # J -> Wh
                return vals if len(vals) == n else [0] * n
            data["zones"].append({
                "name": z["name"], "area": round(z["net_floor_area"], 2),
                "kpi": z.get("kpi", {}), "guids": z.get("guids", []),
                "op": op if len(op) == n else [None] * n,
                "heat": energy("Zone Ideal Loads Supply Air Total Heating Energy"),
                "cool": energy("Zone Ideal Loads Supply Air Total Cooling Energy")})
        return data
    finally:
        con.close()


def _hourly_csv(dataset):
    """CSV text (semicolon-separated, decimal point) with one row per hour:
    month, day, hour, outdoor temperature, then per zone θ_op [°C], heating
    and cooling [Wh]."""
    t = dataset["time"]
    head = ["Month", "Day", "Hour", "Outdoor [C]"]
    for z in dataset["zones"]:
        head += [f"{z['name']} op [C]", f"{z['name']} heating [Wh]",
                 f"{z['name']} cooling [Wh]"]
    lines = [";".join(head)]
    for i in range(len(dataset["out"])):
        row = [t["m"][i], t["d"][i], t["h"][i], dataset["out"][i]]
        for z in dataset["zones"]:
            row += [z["op"][i], z["heat"][i], z["cool"][i]]
        lines.append(";".join("" if v is None else str(v) for v in row))
    return "\n".join(lines) + "\n"


def _report_html(dataset):
    """Self-contained interactive HTML report (no internet, no libraries)."""
    import json
    payload = json.dumps(dataset, ensure_ascii=False, separators=(",", ":"))
    payload = payload.replace("</", "<\\/")
    title = dataset["meta"].get("title", "BIM to BEM results")
    return (_REPORT_TEMPLATE.replace("__TITLE__", title.replace("<", "&lt;"))
            .replace("__DATA__", payload))


def _room_results(sql_path, theta_b, usage, net_floor_area):
    """DIN 4108-2 evaluation and heating demand of a finished room simulation."""
    op = _read_hourly(sql_path, "Zone Operative Temperature", _EP_ZONE)
    kh, hours, t_max = _overheating_degree_hours(op, theta_b, usage)
    heat_j = sum(v for _d, _h, v in _read_hourly(
        sql_path, "Zone Ideal Loads Supply Air Total Heating Energy", "Room Ideal Loads"))
    heat_kwh = heat_j / 3.6e6
    return {"overheating_kh": kh, "hours_above": hours, "max_operative": t_max,
            "n_hours": len(op), "heating_kwh": heat_kwh,
            "heating_kwh_m2": heat_kwh / net_floor_area if net_floor_area > 0 else None}


# =========================================================================== #
#  6  BLENDER
#  Scene properties, viewport, operators, panels and registration.
# =========================================================================== #


# --------------------------------------------------------------------------- #
# Viewport shading and colour state
# --------------------------------------------------------------------------- #

def _set_view3d_shading(shd, shading_type, color_type):
    """Set viewport shading type and solid colour mode.

    Bonsai subscribes (bpy.msgbus) to every write of ``shading.type`` and,
    when the type is SOLID, resets ``color_type`` to MATERIAL in a deferred
    callback — even if the written value was unchanged.  So only write the
    type when it really changes, and in that case re-apply the colour mode
    after Bonsai's callback has run.
    """
    if shd.type != shading_type:
        shd.type = shading_type

        def _reapply():
            try:
                shd.color_type = color_type
            except Exception:
                pass   # viewport closed in the meantime
            return None   # one-shot timer

        bpy.app.timers.register(_reapply, first_interval=0.1)
    shd.color_type = color_type


_VIZ_SLOT_KEY = "bim_bem_viz_slot"
_bim_bem_backup = {}
_bim_bem_shading = {}
_bim_bem_hidden = set()   # names of objects hidden by zone visualization


def _apply_mat_override(obj, mat):
    if not obj.material_slots:
        obj.data.materials.append(None)
        obj.material_slots[0].link = 'OBJECT'
        obj.material_slots[0].material = mat
        obj[_VIZ_SLOT_KEY] = "added"
    else:
        obj[_VIZ_SLOT_KEY] = obj.material_slots[0].link
        obj.material_slots[0].link = 'OBJECT'
        obj.material_slots[0].material = mat


def _restore_mat_override(obj):
    marker = obj.get(_VIZ_SLOT_KEY)
    if marker is None:
        return
    if marker == "added":
        obj.material_slots[0].link = 'DATA'
    else:
        obj.material_slots[0].link = marker
    del obj[_VIZ_SLOT_KEY]


def _make_bim_material(name, rgb, alpha, opaque):
    mat = bpy.data.materials.get(name) or bpy.data.materials.new(name)
    mat.use_nodes = True
    nodes = mat.node_tree.nodes
    links = mat.node_tree.links

    if opaque:
        nodes.clear()
        emit = nodes.new("ShaderNodeEmission")
        out  = nodes.new("ShaderNodeOutputMaterial")
        links.new(emit.outputs["Emission"], out.inputs["Surface"])
        emit.inputs["Color"].default_value    = (rgb[0], rgb[1], rgb[2], 1.0)
        emit.inputs["Strength"].default_value = 1.0
        mat.blend_method = 'OPAQUE'
    else:
        nodes.clear()
        bsdf = nodes.new("ShaderNodeBsdfPrincipled")
        out  = nodes.new("ShaderNodeOutputMaterial")
        links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
        bsdf.inputs["Base Color"].default_value = (rgb[0], rgb[1], rgb[2], 1.0)
        bsdf.inputs["Alpha"].default_value = alpha
        bsdf.inputs["Roughness"].default_value = 0.85
        mat.blend_method = 'BLEND'
    return mat


# --------------------------------------------------------------------------- #
# Data libraries (editable JSON in Blender's user folder)
# --------------------------------------------------------------------------- #

def _library_path(name):
    """Path of the editable JSON library *name* in Blender's user config folder."""
    import os
    folder = bpy.utils.user_resource('CONFIG', path="bim_to_bem", create=True)
    return os.path.join(folder, f"{name}.json")


def _load_user_library(name):
    """The user's own entries of library *name* (their JSON file only).
    Creates an empty file on first use so it is easy to find and edit;
    returns {} if the file cannot be read."""
    import json
    import os
    try:
        path = _library_path(name)
        if not os.path.exists(path):
            with open(path, "w", encoding="utf-8") as f:
                json.dump({}, f)
            return {}
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _load_library(name):
    """Library *name*: the built-in entries, with the user's file adding new
    entries and overriding built-in ones of the same name."""
    import copy
    merged = copy.deepcopy(_DEFAULT_LIBRARIES[name])
    merged.update(_load_user_library(name))
    return merged


def _save_library(name, data):
    """Write the user's entries of library *name* to its JSON file.  Returns the path."""
    import json
    path = _library_path(name)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False, sort_keys=True)
    return path


# --------------------------------------------------------------------------- #
# Data model (stored on the Scene)
# --------------------------------------------------------------------------- #

class BIMQueryOpening(PropertyGroup):
    name: StringProperty()
    kind: StringProperty(default="Window")
    has_area: BoolProperty(default=False)
    area: FloatProperty(default=0.0)
    has_orientation: BoolProperty(default=False)
    azimuth: FloatProperty(default=0.0)
    cardinal: StringProperty(default="")
    glass_fraction: FloatProperty(default=1.0)
    has_frame_data: BoolProperty(default=False)


class BIMQueryOrient(PropertyGroup):
    cardinal: StringProperty()
    wall_area: FloatProperty(default=0.0)
    opening_area: FloatProperty(default=0.0)
    has_wwr: BoolProperty(default=False)
    wwr: FloatProperty(default=0.0)


class BIMQueryUsageFilter(PropertyGroup):
    """One entry per distinct IfcSpaceType usage label."""
    name: StringProperty()
    enabled: BoolProperty(default=True)
    condition: StringProperty(default="heated")  # type: ignore[assignment]
    profile: StringProperty(default="")  # type: ignore[assignment]  # usage profile; "" = suggested


class BIMQuerySpaceItem(PropertyGroup):
    name: StringProperty(name="Name")
    long_name: StringProperty(name="Long Name")
    global_id: StringProperty(name="GlobalId")
    usage_type: StringProperty(name="Usage Type", default="")

    has_result: BoolProperty(default=False)
    has_floor_area: BoolProperty(default=False)
    net_floor_area: FloatProperty(default=0.0)
    has_volume: BoolProperty(default=False)
    net_volume: FloatProperty(default=0.0)

    ext_wall_count: IntProperty(default=0)
    total_wall_area: FloatProperty(default=0.0)
    total_opening_area: FloatProperty(default=0.0)
    window_area: FloatProperty(default=0.0)
    door_area: FloatProperty(default=0.0)
    has_wwr: BoolProperty(default=False)
    wwr: FloatProperty(default=0.0)
    wall_area_source: StringProperty(default="")

    # WFR = window area / net floor area ("Grundflächenbezogener Fensterflächenanteil")
    has_wfr: BoolProperty(default=False)
    wfr: FloatProperty(default=0.0)

    frame_fraction: FloatProperty(default=0.0)
    has_frame_data: BoolProperty(default=False)

    openings: CollectionProperty(type=BIMQueryOpening)
    orient: CollectionProperty(type=BIMQueryOrient)
    notes: StringProperty(default="")


class BIMUValueElement(PropertyGroup):
    """One external envelope element contributing to a space's U-value analysis."""
    global_id: StringProperty()  # type: ignore[assignment]
    kind: StringProperty()       # type: ignore[assignment]  # Wall / Window / Door / Roof / Floor
    area: FloatProperty(default=0.0)      # type: ignore[assignment]
    u_value: FloatProperty(default=0.0)   # type: ignore[assignment]
    u_source: StringProperty()            # type: ignore[assignment]  # model / calculated / default / -
    has_u: BoolProperty(default=False)    # type: ignore[assignment]


class BIMUValueSpaceResult(PropertyGroup):
    """Aggregated U-value results for one queried space."""
    global_id: StringProperty()   # type: ignore[assignment]
    long_name: StringProperty()   # type: ignore[assignment]
    wall_area:         FloatProperty(default=0.0)   # type: ignore[assignment]
    wall_ua:           FloatProperty(default=0.0)   # type: ignore[assignment]
    wall_total:        IntProperty(default=0)        # type: ignore[assignment]
    wall_from_model:   IntProperty(default=0)        # type: ignore[assignment]
    window_area:       FloatProperty(default=0.0)   # type: ignore[assignment]
    window_ua:         FloatProperty(default=0.0)   # type: ignore[assignment]
    window_total:      IntProperty(default=0)        # type: ignore[assignment]
    window_from_model: IntProperty(default=0)        # type: ignore[assignment]
    door_area:         FloatProperty(default=0.0)   # type: ignore[assignment]
    door_ua:           FloatProperty(default=0.0)   # type: ignore[assignment]
    door_total:        IntProperty(default=0)        # type: ignore[assignment]
    door_from_model:   IntProperty(default=0)        # type: ignore[assignment]
    roof_area:         FloatProperty(default=0.0)   # type: ignore[assignment]
    roof_ua:           FloatProperty(default=0.0)   # type: ignore[assignment]
    floor_area:        FloatProperty(default=0.0)   # type: ignore[assignment]
    floor_ua:          FloatProperty(default=0.0)   # type: ignore[assignment]
    h_t:               FloatProperty(default=0.0)   # type: ignore[assignment]  # Σ U·A [W/K]
    a_envelope:        FloatProperty(default=0.0)   # type: ignore[assignment]  # total envelope area [m²]
    phi_t:             FloatProperty(default=0.0)   # type: ignore[assignment]  # Φ_T [W]
    has_phi_t:         BoolProperty(default=False)  # type: ignore[assignment]
    has_result:        BoolProperty(default=False)  # type: ignore[assignment]
    elements: CollectionProperty(type=BIMUValueElement)  # type: ignore[assignment]


def _store_result(item, res):
    item.has_floor_area = res["net_floor_area"] is not None
    item.net_floor_area = float(res["net_floor_area"]) if item.has_floor_area else 0.0
    item.has_volume = res["net_volume"] is not None
    item.net_volume = float(res["net_volume"]) if item.has_volume else 0.0
    item.ext_wall_count = res["ext_wall_count"]
    item.total_wall_area = float(res["total_wall_area"])
    item.total_opening_area = float(res["total_opening_area"])
    item.window_area = float(res["window_area"])
    item.door_area = float(res["door_area"])
    item.has_wwr = res["wwr"] is not None
    item.wwr = float(res["wwr"]) if item.has_wwr else 0.0
    item.wall_area_source = res["wall_area_source"]

    # WFR = total external opening area (windows + doors) / net floor area.
    # DIN 4108-2 §8 counts all Verglasungen (incl. Fenstertüren) as solar-gain
    # elements; all external doors are included conservatively since IFC cannot
    # reliably distinguish glazed from opaque doors.
    item.has_wfr = item.has_floor_area and item.net_floor_area > 0.0
    item.wfr = item.total_opening_area / item.net_floor_area if item.has_wfr else 0.0
    item.frame_fraction = float(res["frame_fraction"])
    item.has_frame_data = res["has_frame_data"]

    item.openings.clear()
    for w in res["openings"]:
        oi = item.openings.add()
        oi.name = w["name"]
        oi.kind = w["kind"]
        oi.has_area = w["has_area"]
        oi.area = float(w["area"])
        oi.has_orientation = w["cardinal"] is not None
        oi.azimuth = float(w["azimuth"]) if w["azimuth"] is not None else 0.0
        oi.glass_fraction = float(w["glass_fraction"])
        oi.has_frame_data = w["has_frame_data"]
        oi.cardinal = w["cardinal"] or ""
    item.orient.clear()
    for c in CARDINALS:
        o = res["orient"][c]
        oi = item.orient.add()
        oi.cardinal = c
        oi.wall_area = float(o["wall"])
        oi.opening_area = float(o["opening"])
        oi.has_wwr = o["wwr"] is not None
        oi.wwr = float(o["wwr"]) if o["wwr"] is not None else 0.0
    item.notes = " | ".join(res["notes"])
    item.has_result = True


# --------------------------------------------------------------------------- #
# Scene settings -> calculations
# --------------------------------------------------------------------------- #

def _get_fc(scene):
    """Look up F_C from the DIN 4108-2 table given current project settings."""
    return _din_fc(scene.bim_project_sonnenschutz, scene.bim_project_g_value,
                   scene.bim_project_verglasung)


def _effective_frame_fraction(item, scene):
    if scene.bim_project_frame_override:
        return scene.bim_project_frame_fraction / 100.0
    return item.frame_fraction


def _s_vorh(item, scene):
    """S_vorh = WFR × (1 - frame_fraction) × g × F_C."""
    if not item.has_wfr or item.net_floor_area <= 0:
        return None
    return _din_s_vorh(item.wfr, _effective_frame_fraction(item, scene),
                       scene.bim_project_g_value, _get_fc(scene))


def _din_szul_components(scene, f_wg, f_neig=0.0, f_nord=0.0):
    """Return (s1, s2, s3, s4, s5, s6, s_zul) for the current project settings.
    f_neig and f_nord are per-space values computed from IFC data;
    f_neig defaults to 0.0 (vertical windows assumed)."""
    return _din_szul_parts(
        scene.bim_project_nutzung, scene.bim_project_klimaregion,
        scene.bim_project_nachtlueftung, scene.bim_project_bauart,
        scene.bim_project_g_value, scene.bim_project_passive_kuehlung,
        f_wg, f_neig, f_nord)


def _space_f_nord(item):
    """Fraction of total opening area facing north (DIN 4108-2 f_nord proxy).
    Uses the N, NE and NW cardinal bins (8-direction scheme)."""
    if item.total_opening_area <= 0.0:
        return 0.0
    north_area = sum(
        o.opening_area for o in item.orient if o.cardinal in ('N', 'NE', 'NW')
    )
    return north_area / item.total_opening_area


def _space_szul(item, scene):
    """Compute S_zul for a single space given current project settings."""
    if not item.has_wfr:
        return None
    _, _, _, _, _, _, szul = _din_szul_components(
        scene, item.wfr, f_neig=0.0, f_nord=_space_f_nord(item)
    )
    return szul


def _space_condition(item, scene):
    """Return 'heated', 'low_heated', or 'unheated' for the space's group."""
    return _group_condition(scene, _item_group_key(item, scene))


def _group_condition(scene, key):
    """Thermal condition the user set for usage group *key* (default 'heated')."""
    for f in _active_filters(scene):
        if f.name == key:
            return f.condition if f.condition in ("heated", "low_heated", "unheated") else "heated"
    return "heated"


def _ifc_group_key(space, scene):
    """Usage group key of an IfcSpace read from the IFC, matching _item_group_key
    for spaces in the room list (usage type, or LongName in long-name mode)."""
    if getattr(scene, "bim_query_group_by", "usage") == "longname":
        return getattr(space, "LongName", None) or ""
    return _get_space_usage_type(space)


def _is_space_heated(item, scene):
    return _space_condition(item, scene) == "heated"


def _weights_dict(scene):
    return {
        'N': scene.bim_query_weight_n,
        'E': scene.bim_query_weight_e,
        'S': scene.bim_query_weight_s,
        'W': scene.bim_query_weight_w,
    }


def _ranking_score(item, scene):
    """Score where higher = more critical, for sorting and colorization.

    wfr         — plain WFR (m² opening / m² floor).
    wfr_orient  — WFR weighted by cardinal solar-exposure (S=1.0, E/W=0.6, N=0.2).
    szul        — DIN 4108-2 S_zul inverted: lower S_zul → higher score (more constrained).
    szul_orient — orientation-weighted WFR divided by S_zul: highest solar risk vs. allowance.
    """
    if not item.has_wfr:
        return 0.0
    metric = scene.bim_query_ranking_metric

    def _orient_weighted():
        if item.net_floor_area <= 0:
            return item.wfr
        w = _weights_dict(scene)
        weighted = sum(
            o.opening_area * w.get(o.cardinal, 0.5)
            for o in item.orient if o.opening_area > 0
        )
        return (weighted / item.net_floor_area) if weighted > 0 else item.wfr

    if metric == 'wfr':
        return item.wfr
    if metric == 'wfr_orient':
        return _orient_weighted()
    if metric == 'szul':
        szul = _space_szul(item, scene)
        if szul is None:
            return 0.0
        # Lower S_zul = tighter constraint = more critical.
        # Invert against reference 0.30 so the score is always ≥ 0.
        return max(0.0, 0.30 - szul)
    if metric == 'szul_orient':
        szul = _space_szul(item, scene)
        if szul is None:
            return 0.0
        # orientation-weighted WFR / S_zul: high solar exposure + tight allowance = worst case.
        # Cap S_zul at 0.01 to avoid division by zero for very highly glazed rooms.
        return _orient_weighted() / max(0.01, szul)
    return 0.0


def _dominant_orientation(item, scene):
    """Cardinal with the highest weighted opening area (orientation-based metrics only)."""
    if scene.bim_query_ranking_metric not in ('wfr_orient', 'szul_orient'):
        return ""
    w = _weights_dict(scene)
    best_card, best_val = "", 0.0
    for o in item.orient:
        val = o.opening_area * w.get(o.cardinal, 0.5)
        if val > best_val:
            best_val, best_card = val, o.cardinal
    return best_card


def _active_filters(scene):
    """Return the filter collection for the active grouping mode."""
    if getattr(scene, "bim_query_group_by", "usage") == "longname":
        return scene.bim_query_longname_filters
    return scene.bim_query_usage_filters


def _item_group_key(item, scene):
    """Return the grouping key for a space item under the active mode."""
    if getattr(scene, "bim_query_group_by", "usage") == "longname":
        return item.long_name
    return item.usage_type


def _sync_usage_filters(scene):
    """Rebuild the active-mode filter list to match current spaces exactly."""
    items = scene.bim_query_spaces
    filters = _active_filters(scene)
    present = sorted({_item_group_key(it, scene) for it in items})
    to_remove = [i for i, f in enumerate(filters) if f.name not in set(present)]
    for i in reversed(to_remove):
        filters.remove(i)
    existing_names = {f.name for f in filters}
    for t in present:
        if t not in existing_names:
            f = filters.add()
            f.name = t
            f.enabled = True


def _on_group_by_change(self, context):
    _sync_usage_filters(context.scene)


def _build_zone_groups(scene, model=None):
    """Return dict: (condition, usage_key, storey_key, component_idx) -> [BIMQuerySpaceItem].

    condition   : 'heated' / 'low_heated' / 'unheated'
    usage_key   : item.usage_type when bim_transform_group_by_usage, else ''
    storey_key  : storey name when NOT bim_transform_cross_storey, else ''
    component_idx: 0-based index of spatially disconnected components within the bin

    Spaces are connected through a shared wall; across storeys (when merging is
    enabled) also through a shared slab - otherwise rooms on different floors
    could never form one zone.
    """
    filters_coll = _active_filters(scene)
    enabled_types = {f.name for f in filters_coll if f.enabled}
    has_filters = len(filters_coll) > 0
    cross_storey   = getattr(scene, "bim_transform_cross_storey",   True)
    group_by_usage = getattr(scene, "bim_transform_group_by_usage", True)

    raw_groups = {}
    for item in scene.bim_query_spaces:
        if not item.has_result:
            continue
        gk = _item_group_key(item, scene)
        if has_filters and gk not in enabled_types:
            continue
        condition = _space_condition(item, scene)
        usage_key = item.usage_type if group_by_usage else ""
        storey_key = ""
        if not cross_storey and model is not None:
            try:
                storey_key = _get_storey(model.by_guid(item.global_id))
            except Exception:
                pass
        raw_groups.setdefault((condition, usage_key, storey_key), []).append(item)

    groups = {}
    for (condition, usage_key, storey_key), items in raw_groups.items():
        if model is None or len(items) <= 1:
            groups[(condition, usage_key, storey_key, 0)] = list(items)
            continue

        gid_to_item = {item.global_id: item for item in items}
        adj = {gid: set() for gid in gid_to_item}
        wall_to_gids = {}
        for item in items:
            try:
                entity = model.by_guid(item.global_id)
            except Exception:
                continue
            for rel in (getattr(entity, "BoundedBy", None) or []):
                if not rel.is_a("IfcRelSpaceBoundary"):
                    continue
                el = getattr(rel, "RelatedBuildingElement", None)
                if el is not None and (el.is_a("IfcWall") or
                                       (cross_storey and el.is_a("IfcSlab"))):
                    wall_to_gids.setdefault(el.GlobalId, []).append(item.global_id)
        for sgids in wall_to_gids.values():
            in_bin = [g for g in sgids if g in gid_to_item]
            for i in range(len(in_bin)):
                for j in range(i + 1, len(in_bin)):
                    adj[in_bin[i]].add(in_bin[j])
                    adj[in_bin[j]].add(in_bin[i])

        visited = set()
        comp_idx = 0
        for start_gid in gid_to_item:
            if start_gid in visited:
                continue
            component = []
            queue = [start_gid]
            while queue:
                cur = queue.pop()
                if cur in visited:
                    continue
                visited.add(cur)
                component.append(gid_to_item[cur])
                queue.extend(adj[cur] - visited)
            groups[(condition, usage_key, storey_key, comp_idx)] = component
            comp_idx += 1

    return groups


def _build_zone_adjacency(model, zone_groups):
    """Return dict: wall GlobalId -> set of zone_keys (heated, group_name) that border it."""
    wall_to_zones = {}
    for key, items in zone_groups.items():
        for item in items:
            try:
                entity = model.by_guid(item.global_id)
            except Exception:
                continue
            for rel in (getattr(entity, "BoundedBy", None) or []):
                if not rel.is_a("IfcRelSpaceBoundary"):
                    continue
                el = getattr(rel, "RelatedBuildingElement", None)
                if el is not None and el.is_a("IfcWall"):
                    wall_to_zones.setdefault(el.GlobalId, set()).add(key)
    return wall_to_zones


# --------------------------------------------------------------------------- #
# Operators: room selector, zones, export
# --------------------------------------------------------------------------- #

class BIM_OT_enable_spatial_decomposition(Operator):
    bl_idname = "bim_query.enable_spatial_decomposition"
    bl_label = "Make Spaces Available"
    bl_description = (
        "Toggle IFC space visibility in the viewport. "
        "Click once to show and unlock spaces; click again to hide them."
    )
    bl_options = {"REGISTER"}

    def execute(self, context):
        def _find_lc(lc, name):
            if lc.name == name:
                return lc
            for child in lc.children:
                r = _find_lc(child, name)
                if r:
                    return r
            return None

        scene = context.scene
        currently_available = scene.bim_spaces_available
        lc = _find_lc(context.view_layer.layer_collection, "IfcSpace")

        tool, _ = _get_ifc_tools()
        model = tool.Ifc.get() if tool else None

        if currently_available:
            # Hide the IfcSpace layer collection and every space object directly.
            if lc is not None:
                lc.hide_viewport = True
            if model:
                for entity in model.by_type("IfcSpace"):
                    try:
                        obj = tool.Ifc.get_object(entity)
                        if obj:
                            obj.hide_viewport = True
                    except Exception:
                        pass
            scene.bim_spaces_available = False
            self.report({"INFO"}, "Spaces are now hidden.")
        else:
            # Un-hide the IfcSpace layer collection and every space object
            # directly — without touching BIMSpatialDecompositionProperties,
            # which affects the whole spatial hierarchy and makes the site
            # visible as an unavoidable side effect.
            if lc is not None:
                lc.hide_viewport = False
                lc.exclude = False
            if model:
                for entity in model.by_type("IfcSpace"):
                    try:
                        obj = tool.Ifc.get_object(entity)
                        if obj:
                            obj.hide_viewport = False
                    except Exception:
                        pass
            scene.bim_spaces_available = True
            self.report({"INFO"}, "Spaces are now visible and selectable.")

        return {"FINISHED"}


class BIM_OT_query_add_selected(Operator):
    bl_idname = "bim_query.add_selected"
    bl_label = "Add Selected Spaces"
    bl_description = "Add selected IfcSpace object(s) to the query list and analyze them"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        tool, ue = _get_ifc_tools()
        if tool is None:
            self.report({"ERROR"}, "Bonsai / IfcOpenShell not available.")
            return {"CANCELLED"}
        model = tool.Ifc.get()
        if model is None:
            self.report({"ERROR"}, "No IFC project loaded in Bonsai.")
            return {"CANCELLED"}
        items = context.scene.bim_query_spaces
        existing = {it.global_id for it in items}
        added = 0
        skipped_non_space = 0
        for obj in context.selected_objects:
            entity = tool.Ifc.get_entity(obj)
            if entity is None:
                continue
            if not entity.is_a("IfcSpace"):
                skipped_non_space += 1
                continue
            if entity.GlobalId in existing:
                continue
            item = items.add()
            item.name = entity.Name or "(unnamed)"
            item.long_name = getattr(entity, "LongName", "") or ""
            item.global_id = entity.GlobalId
            item.usage_type = _get_space_usage_type(entity)
            existing.add(entity.GlobalId)
            _store_result(item, query_space(entity, model, ue))
            added += 1
        if added:
            _sync_usage_filters(context.scene)
        context.scene.bim_query_space_index = max(0, len(items) - 1)
        if added == 0:
            msg = "No new IfcSpace selected."
            if skipped_non_space:
                msg += f" ({skipped_non_space} selected object(s) were not spaces.)"
            self.report({"WARNING"}, msg)
            return {"CANCELLED"}
        if context.scene.bim_uval_results:
            _auto_suppressed[0] = True
            try:
                bpy.ops.bim_query.query_u_values()
            finally:
                _auto_suppressed[0] = False
        self.report({"INFO"}, f"Added and analyzed {added} space(s).")
        _auto_visualise(context, None)
        return {"FINISHED"}


class BIM_OT_query_refresh(Operator):
    bl_idname = "bim_query.refresh"
    bl_label = "Re-analyze"
    bl_description = "Recompute metrics for every space in the list (after model edits)"
    bl_options = {"REGISTER"}

    def execute(self, context):
        tool, ue = _get_ifc_tools()
        if tool is None or tool.Ifc.get() is None:
            self.report({"ERROR"}, "No IFC project loaded in Bonsai.")
            return {"CANCELLED"}
        model = tool.Ifc.get()
        refreshed = 0
        for item in context.scene.bim_query_spaces:
            try:
                entity = model.by_guid(item.global_id)
            except Exception:
                entity = None
            if entity is None:
                item.notes = "Space no longer found in model."
                item.has_result = False
                continue
            item.usage_type = _get_space_usage_type(entity)
            _store_result(item, query_space(entity, model, ue))
            refreshed += 1
        _sync_usage_filters(context.scene)
        if context.scene.bim_uval_results:
            _auto_suppressed[0] = True
            try:
                bpy.ops.bim_query.query_u_values()
            finally:
                _auto_suppressed[0] = False
        self.report({"INFO"}, f"Re-analyzed {refreshed} space(s).")
        _auto_visualise(context, None)
        return {"FINISHED"}


class BIM_OT_query_remove(Operator):
    bl_idname = "bim_query.remove"
    bl_label = "Remove Single Entry"
    bl_description = "Remove the active space from the list"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        scene = context.scene
        items = scene.bim_query_spaces
        idx = scene.bim_query_space_index
        removed_gid = items[idx].global_id if 0 <= idx < len(items) else None
        if removed_gid:
            items.remove(idx)
            scene.bim_query_space_index = min(idx, len(items) - 1)
            for i, res in enumerate(scene.bim_uval_results):
                if res.global_id == removed_gid:
                    scene.bim_uval_results.remove(i)
                    break
        _sync_usage_filters(scene)
        _auto_visualise(context, None)
        return {"FINISHED"}


class BIM_OT_query_clear(Operator):
    bl_idname = "bim_query.clear"
    bl_label = "Clear All"
    bl_description = "Remove all spaces from the list"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        context.scene.bim_query_spaces.clear()
        context.scene.bim_query_space_index = 0
        context.scene.bim_query_usage_filters.clear()
        context.scene.bim_uval_results.clear()
        return {"FINISHED"}


class BIM_OT_query_toggle_usage(Operator):
    bl_idname = "bim_query.toggle_usage"
    bl_label = "Toggle Usage Group"
    bl_description = "Show or hide all spaces with this usage type"
    bl_options = {"REGISTER", "UNDO"}

    usage_name: StringProperty()

    def execute(self, context):
        for f in _active_filters(context.scene):
            if f.name == self.usage_name:
                f.enabled = not f.enabled
                _auto_visualise(context, None)
                return {"FINISHED"}
        return {"CANCELLED"}


class BIM_OT_toggle_heated(Operator):
    bl_idname = "bim_query.toggle_heated"
    bl_label = "Cycle Thermal Condition"
    bl_description = "Cycle thermal conditioning for all spaces in this group"
    bl_options = {"REGISTER", "UNDO"}

    group_name: StringProperty()

    def execute(self, context):
        standard = context.scene.bim_transform_standard
        order = (["heated", "low_heated", "unheated"] if standard == "din_18599_1"
                 else ["heated", "unheated"])
        for f in _active_filters(context.scene):
            if f.name == self.group_name:
                cur = f.condition if f.condition in order else order[0]
                f.condition = order[(order.index(cur) + 1) % len(order)]
                _auto_visualise(context, "heating")
                return {"FINISHED"}
        return {"CANCELLED"}


class BIM_OT_transform_spaces(Operator):
    bl_idname = "bim_query.transform_spaces"
    bl_label = "Transform into Zones"
    bl_description = "Group spaces into IFC zones per the selected standard and colorize the viewport"
    bl_options = {"REGISTER"}

    def execute(self, context):
        status, msg = _create_and_visualize_zones(context)
        self.report({"INFO" if status == "FINISHED" else "WARNING"}, msg)
        return {status}


class BIM_OT_delete_zones(Operator):
    bl_idname  = "bim_query.delete_zones"
    bl_label   = "Delete BEM Zones"
    bl_description = ("Remove all BEM Zone boundary objects from the viewport "
                      "and delete the corresponding IfcZone entities, then save the IFC file")
    bl_options = {"REGISTER"}

    def execute(self, context):
        global _bim_bem_hidden, _bim_bem_backup
        tool, _ = _get_ifc_tools()
        if tool is None or tool.Ifc.get() is None:
            self.report({"WARNING"}, "No IFC project loaded.")
            return {"CANCELLED"}
        model = tool.Ifc.get()

        # Remove Blender zone boundary objects.
        _remove_bem_zone_objects()

        # Remove IfcZone entities from the in-memory model.
        _remove_existing_bem_zones(model)

        # Restore any hidden IFC space objects.
        for obj in context.scene.objects:
            if obj.name in _bim_bem_hidden:
                obj.hide_viewport = False
        _bim_bem_hidden = set()
        # Keep viz_active True so the "Reset Colors" button stays visible if a
        # prior colorization (e.g. heating condition) was active before zones
        # were created.  The user can click Reset Colors to fully restore the
        # original colors; setting viz_active=False here would hide that button
        # and leave colored spaces with no way to reset.

        # Save the updated IFC file.
        try:
            ifc_path = getattr(bpy.context.scene, "BIMProperties", None)
            ifc_path = ifc_path.ifc_file if ifc_path else None
            if ifc_path:
                model.write(ifc_path)
                self.report({"INFO"}, "BEM Zones deleted and IFC file saved.")
            else:
                self.report({"INFO"}, "BEM Zones deleted (IFC not saved — no file path).")
        except Exception as exc:
            self.report({"WARNING"}, f"BEM Zones deleted but IFC save failed: {exc}")
        _auto_visualise(context, "heating")
        return {"FINISHED"}


class BIM_OT_export_zones(Operator):
    bl_idname  = "bim_query.export_zones"
    bl_label   = "Export Zones (JSON)"
    bl_description = ("Export BEM zone summary — name, thermal condition, storey, "
                      "member spaces, and total floor area — as a JSON file")
    bl_options = {"REGISTER"}

    filepath: StringProperty(subtype="FILE_PATH")  # type: ignore[assignment]
    filter_glob: StringProperty(default="*.json", options={"HIDDEN"})  # type: ignore[assignment]

    def invoke(self, context, event):
        self.filepath = "bem_zones.json"
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        import json as _json
        tool, ue = _get_ifc_tools()
        if tool is None or tool.Ifc.get() is None:
            self.report({"WARNING"}, "No IFC project loaded.")
            return {"CANCELLED"}
        model = tool.Ifc.get()
        scene  = context.scene

        zone_groups = _build_zone_groups(scene, model)
        if not zone_groups:
            self.report({"WARNING"}, "No zones to export — run 'Transform into Zones' first.")
            return {"CANCELLED"}

        export_data = {"zones": []}
        for (condition, usage_key, storey_key, comp_idx), items in sorted(
                zone_groups.items(), key=lambda x: (x[0][2], x[0][0], x[0][1], x[0][3])):
            cond = _cond_label(condition)
            spaces = []
            total_area = 0.0
            for item in items:
                space_entry = {
                    "name":       item.name,
                    "long_name":  item.long_name,
                    "global_id":  item.global_id,
                    "usage_type": item.usage_type,
                }
                if item.has_result and item.net_floor_area > 0.0:
                    space_entry["net_floor_area_m2"] = round(item.net_floor_area, 4)
                    total_area += item.net_floor_area
                spaces.append(space_entry)
            parts = [cond] + ([usage_key] if usage_key else []) + ([storey_key] if storey_key else [])
            comp_suffix = f" ({comp_idx + 1})" if comp_idx > 0 else ""
            zone_entry = {
                "name":                " ".join(parts) + comp_suffix,
                "thermal_condition":   condition,
                "usage_type":          usage_key,
                "storey":              storey_key,
                "component":           comp_idx,
                "space_count":         len(items),
                "total_floor_area_m2": round(total_area, 4),
                "spaces":              spaces,
            }
            export_data["zones"].append(zone_entry)

        try:
            fp = self.filepath if self.filepath.endswith(".json") else self.filepath + ".json"
            with open(fp, "w", encoding="utf-8") as f:
                _json.dump(export_data, f, indent=2, ensure_ascii=False)
            self.report({"INFO"}, f"Exported {len(export_data['zones'])} zone(s) to {fp}")
        except Exception as exc:
            self.report({"ERROR"}, f"Export failed: {exc}")
            return {"CANCELLED"}
        return {"FINISHED"}


# --------------------------------------------------------------------------- #
# Zone boundary objects (DIN V 18599-1 / VDI 6020 / VDI 2078 / ASHRAE 140)
# --------------------------------------------------------------------------- #

def _get_wall_thickness(wall, ue, unit_scale=1.0, wall_obj=None):
    """Return wall thickness in metres, or None if not found.

    1.–2. IFC data via _ifc_wall_thickness (quantities, then Pset_WallCommon).
    3. Blender bounding-box fallback: smallest dimension of *wall_obj*
       (typical for walls modelled as flat extrusions where the thin edge
       is the thickness, 5 cm – 1 m sanity range).
    """
    t = _ifc_wall_thickness(wall, ue, unit_scale)
    if t is not None:
        return t
    # Fallback: smallest Blender object dimension (in Blender world metres).
    if wall_obj is not None and wall_obj.type == 'MESH':
        try:
            dims = sorted(d for d in wall_obj.dimensions if d > 0.001)
            if dims and 0.05 <= dims[0] <= 1.0:
                return float(dims[0])
        except Exception:
            pass
    return None


def _remove_bem_zone_objects():
    """Delete Blender objects and collection previously created by this tool."""
    import bpy  # type: ignore[import]
    coll = bpy.data.collections.get(_BEM_ZONE_COLL)
    if coll is None:
        return
    for obj in list(coll.objects):
        mesh = obj.data if obj.type == 'MESH' else None
        bpy.data.objects.remove(obj, do_unlink=True)
        if mesh and mesh.users == 0:
            bpy.data.meshes.remove(mesh)
    bpy.data.collections.remove(coll)


def _add_wall_faces_to_bm(bm, wall_obj, bm_mod):
    """Copy all faces of *wall_obj* (world coordinates) into *bm*.

    Fills the wall-thickness gap that would otherwise appear between the
    inner-face boundary surfaces of two adjacent IFC spaces whose shared
    internal wall has been dissolved from the zone boundary surface set.
    Bonsai stores Blender mesh vertices in metres, matching the world-space
    coordinates produced by the boundary-surface pipeline.
    """
    mx  = wall_obj.matrix_world
    tmp = bm_mod.new()
    tmp.from_mesh(wall_obj.data)
    for face in tmp.faces:
        if len(face.verts) < 3:
            continue
        try:
            wv = [bm.verts.new((mx @ v.co)[:]) for v in face.verts]
            bm.faces.new(wv)
        except Exception:
            pass
    tmp.free()


def _add_slab_to_bm(bm, inner_w, outer_w):
    """Add a closed slab (inner face + midplane cap + side quads) to *bm*.

    Used to extend a zone boundary from the IFC space's inner wall face out to
    the wall midplane, implementing the DIN V 18599-1 convention for
    heated / unheated zone interfaces (Stage 2).
    """
    nv = len(inner_w)
    if nv < 3:
        return
    try:
        bm.faces.new([bm.verts.new(v) for v in inner_w])
    except Exception:
        pass
    try:
        bm.faces.new([bm.verts.new(v) for v in reversed(outer_w)])
    except Exception:
        pass
    for i in range(nv):
        j = (i + 1) % nv
        try:
            bm.faces.new([bm.verts.new(inner_w[i]),
                          bm.verts.new(inner_w[j]),
                          bm.verts.new(outer_w[j]),
                          bm.verts.new(outer_w[i])])
        except Exception:
            pass


def _space_to_world(space, placement_mod, np_mod, unit_scale):
    """(world_xf, to_world) for an IfcSpace: its placement matrix (project units)
    and a function mapping space-local boundary vertices to world metres."""
    world_xf = None
    op = getattr(space, "ObjectPlacement", None)
    if op is not None:
        try:
            world_xf = placement_mod.get_local_placement(op)
        except Exception:
            pass

    def _to_world(v_local):
        """Project-unit local → metre world coordinates."""
        if world_xf is not None:
            w = world_xf @ np_mod.array([v_local[0], v_local[1], v_local[2], 1.0])
            return (float(w[0]) * unit_scale,
                    float(w[1]) * unit_scale,
                    float(w[2]) * unit_scale)
        return (float(v_local[0]) * unit_scale,
                float(v_local[1]) * unit_scale,
                float(v_local[2]) * unit_scale)

    return world_xf, _to_world


def _exterior_wall_inner_face(verts, normal, centroid, space_ctr, world_xf, to_world,
                              thickness, flag_external, np_mod):
    """Inner-face polygon (world metres) of an exterior wall boundary.

    Normally the boundary polygon already lies on the inner face.  Some exporters
    flag exterior walls INTERNAL (seen in Smiley West 1.OG); then the polygon lies
    on the OUTER face and is shifted inward by the wall thickness.  Returns None
    if the outward direction cannot be determined.
    """
    if flag_external:
        return [to_world(v) for v in verts]
    off = _compute_wall_offset(normal, centroid, space_ctr, world_xf, thickness, np_mod)
    if off is None:
        return None
    return [(v[0] - off[0], v[1] - off[1], v[2] - off[2]) for v in (to_world(v) for v in verts)]


def _zone_footprint(zone_key, items, model, tool, ue, np_mod, placement_mod, bm_mod,
                    unit_scale, wall_to_zones, standard):
    """Assemble one zone from its IFC space boundaries and reduce it to a clean
    2.5-D footprint.  Shared by the Blender zone objects and the BEM export, so
    both apply the same boundary placement rules (see _create_zone_boundary_objects).

    Returns (bm, footprint, z_lo, z_hi, has_boundary_geometry): *bm* is the raw
    bmesh (caller frees it), *footprint* a Shapely (Multi)Polygon in world metres
    or None when Shapely failed, z_lo / z_hi the height range of the zone.
    """
    condition = zone_key[0]
    bm = bm_mod.new()
    dissolved_wall_gids = set()   # intra-zone walls → fill with solid mesh
    zone_has_boundary_geom = False   # track if any boundary polygon was found

    for item in items:
        try:
            entity = model.by_guid(item.global_id)
        except Exception:
            continue

        # Space → world transform (translations in project units, result in metres).
        world_xf, _to_world = _space_to_world(entity, placement_mod, np_mod, unit_scale)

        boundaries = [r for r in (getattr(entity, "BoundedBy", None) or [])
                      if r.is_a("IfcRelSpaceBoundary")]

        # Pre-compute geometry for every boundary of this space
        geom_cache = {}
        for rel in boundaries:
            try:
                g = _boundary_geometry(rel, np_mod, placement_mod, unit_scale)
            except Exception:
                g = None
            if g is not None:
                geom_cache[rel.id()] = g
        if geom_cache:
            zone_has_boundary_geom = True

        # Approximate space centroid (space-local frame) for outward-normal
        # determination in Stage 2 cross-zone slab extrusion.
        _all_ctrs = [geom_cache[r.id()][1] for r in boundaries
                     if r.id() in geom_cache]
        space_ctr = (np_mod.mean(np_mod.array(_all_ctrs), axis=0)
                     if _all_ctrs else None)

        for rel in boundaries:
            el = getattr(rel, "RelatedBuildingElement", None)
            if el is None:
                continue

            g = geom_cache.get(rel.id())
            if g is None:
                continue
            _area, _centroid, _normal, verts = g

            flag = (getattr(rel, "InternalOrExternalBoundary", None) or "").upper()

            # ----------------------------------------------------------------
            # Classify the boundary element.
            #
            # An exterior wall is identified by the IFC boundary flag OR by
            # Pset_WallCommon.IsExternal = True.  The second check is a
            # data-quality fallback: some IFC exporters set the boundary flag
            # to INTERNAL for exterior walls (confirmed in Smiley West 1.OG),
            # which would otherwise cause the full wall solid to be dissolved
            # into the zone mesh and push its envelope beyond the building skin.
            # ----------------------------------------------------------------
            is_wall        = el.is_a("IfcWall")
            is_ext_by_flag = flag.startswith("EXTERNAL")
            is_ext_by_pset = is_wall and _is_external_wall(el, ue)

            # ---- Stage EXT: exterior wall → extend zone to outer building face ----
            # Gate on Pset_WallCommon.IsExternal = True to confirm the wall is truly
            # on the building skin.  Walls that carry flag=EXTERNAL but have
            # IsExternal=False are interior walls with a bad flag; without pset
            # confirmation they fall through to Stage 1/2 below, preventing a slab
            # from being incorrectly inserted in the middle of a merged zone.
            if is_wall and is_ext_by_pset:
                if is_ext_by_flag:
                    # Both flag and pset agree: inner-face polygon correctly positioned.
                    # ASHRAE 140-2020: boundary = inner face → add polygon flat (no slab).
                    # DIN V 18599-1 / VDI 2078: extrude outward by full T (outer face).
                    # VDI 6020: extrude outward by T/2 (wall centre).
                    if len(verts) >= 3:
                        if standard == 'ashrae_140':
                            try:
                                bm.faces.new([bm.verts.new(_to_world(v)) for v in verts])
                            except Exception:
                                pass
                        else:
                            _wo = tool.Ifc.get_object(el) if tool else None
                            T = _get_wall_thickness(el, ue, unit_scale, _wo) or 0.20
                            ext_offset = T * 0.5 if standard == 'vdi_6020' else T
                            off = _compute_wall_offset(
                                _normal, _centroid, space_ctr, world_xf, ext_offset, np_mod)
                            if off is not None:
                                inner_w = [_to_world(v) for v in verts]
                                outer_w = [(v[0]+off[0], v[1]+off[1], v[2]+off[2])
                                           for v in inner_w]
                                _add_slab_to_bm(bm, inner_w, outer_w)
                else:
                    # Pset confirms exterior, flag is INTERNAL (IFC data quality
                    # bug, Smiley West 1.OG).  The polygon is at the OUTER face.
                    # ASHRAE 140-2020: boundary = inner face → shift inward by T, add flat.
                    # DIN V 18599-1 / VDI 2078: slab outer face → inner face (T inward).
                    # VDI 6020: slab outer face → midplane (T/2 inward).
                    if len(verts) >= 3:
                        _wo = tool.Ifc.get_object(el) if tool else None
                        T   = _get_wall_thickness(el, ue, unit_scale, _wo) or 0.20
                        if standard == 'ashrae_140':
                            inner_w = _exterior_wall_inner_face(
                                verts, _normal, _centroid, space_ctr, world_xf, _to_world,
                                T, False, np_mod)
                            if inner_w is not None:
                                try:
                                    bm.faces.new([bm.verts.new(v) for v in inner_w])
                                except Exception:
                                    pass
                            else:
                                dissolved_wall_gids.add(el.GlobalId)
                        else:
                            ext_offset = T * 0.5 if standard == 'vdi_6020' else T
                            off = _compute_wall_offset(
                                _normal, _centroid, space_ctr, world_xf, ext_offset, np_mod)
                            if off is not None:
                                neg = (-off[0], -off[1], -off[2])
                                outer_w = [_to_world(v) for v in verts]
                                inner_w = [(v[0]+neg[0], v[1]+neg[1], v[2]+neg[2])
                                           for v in outer_w]
                                _add_slab_to_bm(bm, inner_w, outer_w)
                            else:
                                dissolved_wall_gids.add(el.GlobalId)
                continue

            if is_wall and flag == "INTERNAL":
                adj_zones = wall_to_zones.get(el.GlobalId, set())
                if adj_zones <= {zone_key}:
                    # ---- Stage 1: intra-zone wall → fill with Blender solid ----
                    dissolved_wall_gids.add(el.GlobalId)
                elif len(verts) >= 3:
                    # ---- Stage 2: cross-zone wall --------------------------------
                    # DIN V 18599-1:
                    #   a) Heated ↔ Unheated: heated side +T (outer face), unheated = inner face.
                    #   b) Same thermal condition, different zones: midplane (+T/2).
                    #
                    # VDI 6020:
                    #   a) Heated ↔ Unheated: midplane (+T/2) for BOTH sides.
                    #   b) Same thermal condition, different zones: inner face (0).
                    #
                    # VDI 2078:
                    #   All interior cross-zone walls → inner face (0) regardless of condition.
                    #
                    # ASHRAE 140-2020:
                    #   All interior cross-zone walls → midplane (+T/2) regardless of condition.
                    # ---------------------------------------------------------------
                    other_zones      = adj_zones - {zone_key}
                    # For boundary placement, what matters is conditioned vs unheated —
                    # heated and low_heated are both "conditioned" and meet at midplane.
                    this_conditioned = condition != "unheated"
                    adj_conditioned  = {z[0] != "unheated" for z in other_zones}
                    thermal_mismatch = bool(adj_conditioned - {this_conditioned})

                    _wo = tool.Ifc.get_object(el) if tool else None
                    T = _get_wall_thickness(el, ue, unit_scale, _wo) or 0.20

                    if standard == 'vdi_2078':
                        offset = 0.0           # inner face — all cross-zone walls
                    elif standard == 'ashrae_140':
                        offset = T * 0.5       # midplane — all cross-zone walls
                    elif standard == 'vdi_6020':
                        if thermal_mismatch:
                            offset = T * 0.5   # midplane for both sides
                        else:
                            offset = 0.0       # inner face — wall not included in either zone
                    else:  # din_18599_1
                        if thermal_mismatch:
                            # conditioned side (heated or low_heated) includes wall; unheated gets inner face
                            offset = T if this_conditioned else 0.0
                        else:
                            offset = T * 0.5

                    if offset > 1e-6:
                        off = _compute_wall_offset(
                            _normal, _centroid, space_ctr, world_xf, offset, np_mod)
                        if off is not None:
                            inner_w = [_to_world(v) for v in verts]
                            outer_w = [(v[0]+off[0], v[1]+off[1], v[2]+off[2])
                                       for v in inner_w]
                            _add_slab_to_bm(bm, inner_w, outer_w)
                    else:
                        # Boundary = inner face: add the polygon unchanged.
                        try:
                            bm.faces.new([bm.verts.new(_to_world(v)) for v in verts])
                        except Exception:
                            pass
                continue

            # ---- Default: floors, ceilings → keep inner-face polygon --------
            if len(verts) >= 3:
                try:
                    bm_verts = [bm.verts.new(_to_world(v)) for v in verts]
                    bm.faces.new(bm_verts)
                except Exception:
                    pass

    # ---- Fill intra-zone gaps -------------------------------------------
    # Add the Blender mesh of each dissolved internal wall.  The wall solid
    # (a box with its door/window cutouts) fills the wall-thickness gap
    # between the inner-face boundary surfaces of the two adjacent spaces,
    # removing dark bands without any loop-bridging heuristic.
    for gid in dissolved_wall_gids:
        try:
            wall_entity = model.by_guid(gid)
            wall_obj    = tool.Ifc.get_object(wall_entity)
            if wall_obj is not None and wall_obj.type == 'MESH':
                _add_wall_faces_to_bm(bm, wall_obj, bm_mod)
        except Exception:
            pass

    # ---- Shapely footprint: rebuild zone as a clean closed solid -----------
    # Pipeline:
    # 1. Collect horizontal face polygons from the assembled bmesh.
    # 2. Union + morphological closing (CLOSE_R) to fill corner notches where
    #    internal walls meet the facade or two external walls meet.
    # 3. simplify(0.001) removes collinear/near-duplicate vertices produced
    #    by the closing operation.
    # 4. buffer(0.001) + simplify(0.001) resolves self-touching "figure-8"
    #    rings that arise where two zone pieces share only a single edge.
    # 5. Fill holes < MIN_HOLE_AREA (corner artefacts, not real rooms).
    # 6. Extrude to a closed shell using edge-loop + triangle_fill for the
    #    floor/ceiling (handles concave polygons robustly) and quads for walls.
    # Falls back to the raw bmesh if Shapely is unavailable.
    CLOSE_R       = 0.20   # morphological closing radius (m)
    MIN_HOLE_AREA = 0.5    # holes smaller than this (m²) are filled

    _shapely_ok  = False
    _footprint   = None
    _fp_z_lo     = None
    _fp_z_hi     = None

    if bm.verts:
        try:
            from shapely.geometry import Polygon as _ShPoly
            from shapely.ops import unary_union as _shunion

            # Face normals are zero on a programmatically-assembled bmesh
            # until explicitly computed — must call before reading face.normal.z
            bm.normal_update()

            _z_vals = [v.co.z for v in bm.verts]
            _fp_z_lo = min(_z_vals)
            _fp_z_hi = max(_z_vals)

            _face_polys = []
            for face in bm.faces:
                if abs(face.normal.z) > 0.5:
                    _coords = [(v.co.x, v.co.y) for v in face.verts]
                    try:
                        _p = _ShPoly(_coords)
                        if _p.is_valid and not _p.is_empty and _p.area > 1e-4:
                            _face_polys.append(_p)
                    except Exception:
                        pass

            if _face_polys:
                _merged = _shunion(_face_polys)
                _fp = (_merged
                       .buffer(CLOSE_R, join_style=2)
                       .buffer(-CLOSE_R, join_style=2))

                # Remove collinear/near-duplicate vertices from closing
                _fp = _fp.simplify(0.001)
                # Resolve self-touching "figure-8" rings (single-edge joins)
                _fp = _fp.buffer(0.001).simplify(0.001)

                # Fill holes that are corner artefacts (too small to be rooms)
                def _fill_small_holes(poly):
                    if poly.geom_type == "Polygon":
                        _kept = [h for h in poly.interiors
                                 if _ShPoly(h).area >= MIN_HOLE_AREA]
                        return _ShPoly(poly.exterior, _kept)
                    elif poly.geom_type == "MultiPolygon":
                        return _shunion([_fill_small_holes(g) for g in poly.geoms])
                    return poly

                _fp = _fill_small_holes(_fp)

                # Fill small step-corners where two external walls meet at a
                # building corner.  Morphological closing cannot fill these because
                # the closing radius equals the wall thickness, so the fill cancels
                # out.  Instead, for each concave vertex B between neighbours A and
                # C: if the missing-corner triangle area is tiny (< MAX_STEP m²),
                # replace B with the outer right-angle corner D — the bounding-box
                # corner of (A, C) that lies outside the polygon.  Large concavities
                # (L-shapes, stairwells) are left untouched.
                def _fix_step_corners(poly, max_step=0.12):
                    if poly.geom_type != "Polygon":
                        return poly
                    def _fix_ring(coords_in):
                        pts = list(coords_in)[:-1]
                        n = len(pts)
                        out = []
                        i = 0
                        while i < n:
                            A = pts[(i - 1) % n]
                            B = pts[i]
                            C = pts[(i + 1) % n]
                            ax, ay = A[0] - B[0], A[1] - B[1]
                            cx, cy = C[0] - B[0], C[1] - B[1]
                            cross = ax * cy - ay * cx   # negative → concave
                            if cross < -1e-6 and abs(cross) * 0.5 < max_step:
                                cands = [
                                    (min(A[0], C[0]), min(A[1], C[1])),
                                    (min(A[0], C[0]), max(A[1], C[1])),
                                    (max(A[0], C[0]), min(A[1], C[1])),
                                    (max(A[0], C[0]), max(A[1], C[1])),
                                ]
                                replaced = False
                                for cand in cands:
                                    not_A = (abs(cand[0]-A[0])>0.001
                                             or abs(cand[1]-A[1])>0.001)
                                    not_C = (abs(cand[0]-C[0])>0.001
                                             or abs(cand[1]-C[1])>0.001)
                                    if not_A and not_C:
                                        from shapely.geometry import Point as _Pt
                                        if not poly.contains(_Pt(cand)):
                                            out.append(cand)
                                            i += 1
                                            replaced = True
                                            break
                                if replaced:
                                    continue
                            out.append(B)
                            i += 1
                        return out + [out[0]]
                    try:
                        new_ext = _fix_ring(_fp.exterior.coords)
                        new_holes = [_fix_ring(h.coords) for h in _fp.interiors]
                        fixed = _ShPoly(new_ext, new_holes)
                        return fixed.simplify(0.001)
                    except Exception:
                        return poly

                _fp = _fix_step_corners(_fp)

                if not _fp.is_empty:
                    _footprint  = _fp
                    _shapely_ok = True

        except ImportError:
            pass   # Shapely not available — fall back to raw bmesh below
        except Exception:
            pass   # Don't abort zone creation on footprint failure

    return bm, (_footprint if _shapely_ok else None), _fp_z_lo, _fp_z_hi, zone_has_boundary_geom


def _create_zone_boundary_objects(context, zone_groups, space_color_map,
                                   standard='din_18599_1'):
    """
    Build one Blender mesh object per zone by merging all constituent IFC spaces.

    *standard* controls how zone boundaries are placed at walls:

    DIN V 18599-1:
      Stage EXT  – Exterior wall: extrude outward by full T → zone reaches outer face.
      Stage 1    – Internal wall within the same zone: dissolve (fill with wall solid).
      Stage 2a   – Cross-zone, heated ↔ unheated: heated +T, unheated = inner face.
      Stage 2b   – Cross-zone, same thermal condition: midplane (+T/2 each side).

    VDI 6020:
      Stage EXT  – Exterior wall: extrude outward by T/2 → zone reaches wall centre.
      Stage 1    – Internal wall within the same zone: dissolve (same as above).
      Stage 2a   – Cross-zone, heated ↔ unheated: midplane (+T/2 each side).
      Stage 2b   – Cross-zone, same thermal condition: inner face (0) for each side.

    VDI 2078:
      Stage EXT  – Exterior wall: extrude outward by full T → zone reaches outer face.
      Stage 1    – Internal wall within the same zone: dissolve (same as above).
      Stage 2     – ALL cross-zone interior walls: inner face (0) regardless of thermal condition.

    ASHRAE 140-2020:
      Stage EXT  – Exterior wall: inner face only (0) → zone stops at inner surface of outer wall.
      Stage 1    – Internal wall within the same zone: dissolve (same as above).
      Stage 2     – ALL cross-zone interior walls: midplane (+T/2) regardless of thermal condition.

    Default   – All other boundaries (floors, ceilings): add the inner-face polygon unchanged.
    Weld coincident vertices with remove_doubles (1 cm tolerance).

    Objects land in a 'BEM Zones' collection visible in the Blender outliner.
    Returns (n_created, warnings) where warnings is a list of human-readable
    strings about missing geometry, empty zones, or non-convex walls.
    """
    import bpy       # type: ignore[import]
    import bmesh as bm_mod  # type: ignore[import]

    warnings = []
    tool, ue = _get_ifc_tools()
    if tool is None:
        return 0, ["Bonsai not available — cannot create zone boundaries."]
    model = tool.Ifc.get()
    np_mod, placement_mod = _get_geom_tools()
    if np_mod is None:
        return 0, ["NumPy or ifcopenshell.util.placement not available — "
                   "zone boundary geometry cannot be built."]
    unit_scale = _get_unit_scale(model)

    # wall_gid → set of zone_keys that have a space boundary on that wall
    wall_to_zones = _build_zone_adjacency(model, zone_groups)

    _remove_bem_zone_objects()
    zone_coll = bpy.data.collections.new(_BEM_ZONE_COLL)
    context.scene.collection.children.link(zone_coll)

    n_created = 0

    for (condition, usage_key, storey_key, comp_idx), items in zone_groups.items():
        zone_key   = (condition, usage_key, storey_key, comp_idx)
        zone_color = space_color_map.get(items[0].global_id if items else None,
                                         (0.5, 0.5, 0.5))

        cond_label   = _cond_label(condition)
        usage_label  = f"_{usage_key}"  if usage_key  else ""
        storey_label = f"_{storey_key}" if storey_key else ""
        comp_label   = f"_{comp_idx + 1}" if comp_idx > 0 else ""
        obj_name     = f"Zone_{cond_label}{usage_label}{storey_label}{comp_label}"

        bm, _footprint, _fp_z_lo, _fp_z_hi, zone_has_boundary_geom = _zone_footprint(
            zone_key, items, model, tool, ue, np_mod, placement_mod, bm_mod,
            unit_scale, wall_to_zones, standard)
        _shapely_ok = _footprint is not None

        if not bm.verts:
            bm.free()
            if not zone_has_boundary_geom:
                warnings.append(
                    f"Zone '{obj_name}': no IFC space boundary geometry found "
                    f"(missing ConnectionGeometry on IfcRelSpaceBoundary). "
                    f"Boundary object skipped."
                )
            else:
                warnings.append(
                    f"Zone '{obj_name}': boundary geometry produced an empty mesh "
                    f"(all faces degenerate or wall solids unavailable). "
                    f"Boundary object skipped."
                )
            continue

        if _shapely_ok and _footprint is not None:
            # Build a new clean bmesh from the Shapely footprint shell.
            # Walls are simple quads. Floor/ceiling uses edge-loop + triangle_fill
            # so concave and L-shaped polygons are filled without self-intersection.
            bm.free()
            bm = bm_mod.new()

            def _add_cap_ring(ring_coords, z, flip):
                """Add a triangulated floor/ceiling cap for one polygon ring."""
                pts = list(ring_coords)[:-1]
                if len(pts) < 3:
                    return
                if flip:
                    pts = pts[::-1]
                cap_verts = [bm.verts.new((x, y, z)) for x, y in pts]
                cap_edges = []
                for i in range(len(cap_verts)):
                    try:
                        cap_edges.append(
                            bm.edges.new([cap_verts[i],
                                          cap_verts[(i + 1) % len(cap_verts)]])
                        )
                    except Exception:
                        pass
                bm_mod.ops.triangle_fill(bm, use_beauty=True, edges=cap_edges)

            def _add_walls_ring(ring_coords, z_lo, z_hi):
                pts = list(ring_coords)[:-1]
                n = len(pts)
                for i in range(n):
                    x0, y0 = pts[i]
                    x1, y1 = pts[(i + 1) % n]
                    v0 = bm.verts.new((x0, y0, z_lo))
                    v1 = bm.verts.new((x1, y1, z_lo))
                    v2 = bm.verts.new((x1, y1, z_hi))
                    v3 = bm.verts.new((x0, y0, z_hi))
                    try:
                        bm.faces.new([v0, v1, v2, v3])
                    except Exception:
                        pass

            def _extrude_polygon(poly, z_lo, z_hi):
                if poly.geom_type == "MultiPolygon":
                    for part in poly.geoms:
                        _extrude_polygon(part, z_lo, z_hi)
                    return
                _add_cap_ring(poly.exterior.coords, z_lo, flip=False)
                _add_cap_ring(poly.exterior.coords, z_hi, flip=True)
                _add_walls_ring(poly.exterior.coords, z_lo, z_hi)
                for interior in poly.interiors:
                    _add_cap_ring(interior.coords, z_lo, flip=True)
                    _add_cap_ring(interior.coords, z_hi, flip=False)
                    _add_walls_ring(interior.coords, z_lo, z_hi)

            _extrude_polygon(_footprint, _fp_z_lo, _fp_z_hi)

        # Weld coincident vertices and fix normals.
        bm_mod.ops.remove_doubles(bm, verts=list(bm.verts), dist=0.005)
        bm_mod.ops.recalc_face_normals(bm, faces=list(bm.faces))

        mesh = bpy.data.meshes.new(obj_name)
        bm.to_mesh(mesh)
        bm.free()
        mesh.update()

        obj = bpy.data.objects.new(obj_name, mesh)
        zone_coll.objects.link(obj)
        mat = _make_bim_material(f"BEM_Zone_{obj_name}", zone_color, 1.0, True)
        obj.data.materials.append(mat)
        obj.color = (zone_color[0], zone_color[1], zone_color[2], 1.0)
        obj["bim_bem_zone"] = True
        obj["bim_bem_color"] = list(zone_color[:3])

        n_created += 1

    return n_created, warnings


def _create_and_visualize_zones(context):
    """Create IfcZone entities and colorize the viewport. Returns (status, msg)."""
    global _bim_bem_backup, _bim_bem_shading, _bim_bem_hidden
    tool, _ = _get_ifc_tools()
    if tool is None or tool.Ifc.get() is None:
        return "CANCELLED", "No IFC project loaded."
    model = tool.Ifc.get()
    scene = context.scene

    try:
        import ifcopenshell.guid as _guid  # type: ignore[import]
    except Exception:
        return "CANCELLED", "ifcopenshell not available."

    zone_groups = _build_zone_groups(scene, model)
    if not zone_groups:
        return "CANCELLED", "No spaces available — add spaces in the Room Selector first."

    # Spatial-connectivity check: warn about disconnected spaces within a zone.
    connectivity_warnings = _check_zone_connectivity(model, zone_groups)

    _remove_existing_bem_zones(model)

    owner_history = next(iter(model.by_type("IfcOwnerHistory")), None)

    # Create one IfcZone per group and assign member spaces.
    space_color_map = {}   # global_id -> rgb tuple
    color_key_map   = {}   # condition -> rgb tuple
    cond_idx        = {"heated": 0, "low_heated": 0, "unheated": 0}

    for (condition, usage_key, storey_key, comp_idx), items in zone_groups.items():
        if condition not in color_key_map:
            color_key_map[condition] = _zone_color(cond_idx.get(condition, 0), condition)
            cond_idx[condition] = cond_idx.get(condition, 0) + 1
        color = color_key_map[condition]

        cond_part   = _cond_label(condition)
        usage_part  = f" {usage_key}"   if usage_key   else ""
        storey_part = f" {storey_key}"  if storey_key  else ""
        comp_part   = f" ({comp_idx + 1})" if comp_idx > 0 else ""
        zone_name   = f"{cond_part}{usage_part}{storey_part}{comp_part}"

        zone_kw = {"GlobalId": _guid.new(), "Name": zone_name,
                   "Description": _BEM_ZONE_TAG}
        if owner_history:
            zone_kw["OwnerHistory"] = owner_history
        zone = model.create_entity("IfcZone", **zone_kw)

        members = []
        for item in items:
            try:
                members.append(model.by_guid(item.global_id))
                space_color_map[item.global_id] = color
            except Exception:
                pass

        if members:
            rel_kw = {"GlobalId": _guid.new(), "RelatedObjects": members,
                      "RelatingGroup": zone}
            if owner_history:
                rel_kw["OwnerHistory"] = owner_history
            model.create_entity("IfcRelAssignsToGroup", **rel_kw)

    # Build DIN V 18599-1 boundary objects and place them in "BEM Zones" collection
    n_objs, geom_warnings = _create_zone_boundary_objects(
        context, zone_groups, space_color_map,
        standard=scene.bim_transform_standard)

    # Viewport: the zone objects are shown only while the visualisation follows
    # the user's actions (Visualisation › Show); otherwise they stay hidden.
    if not _auto_visualise(context, "zones"):
        coll = bpy.data.collections.get(_BEM_ZONE_COLL)
        if coll is not None:
            coll.hide_viewport = True

    # Re-apply climate and usage profiles to the new zones (milestone 3).
    try:
        _write_climate_and_profiles(context)
    except Exception as exc:
        geom_warnings.append(f"Usage profiles could not be written to the new zones: {exc}")

    # Save IFC zones to file so they persist between sessions.
    try:
        import bpy as _bpy
        _props = getattr(_bpy.context.scene, "BIMProperties", None)
        ifc_path = _props.ifc_file if _props else None
        if ifc_path:
            model.write(ifc_path)
    except Exception:
        geom_warnings.append("IFC zones created in memory but could not be saved to disk "
                             "(no file path found — save the project first).")

    # Compose the status message; surface all warnings via INFO reports.
    all_warnings = connectivity_warnings + geom_warnings
    msg = (f"Created {len(zone_groups)} IFC zone(s), "
           f"{n_objs} boundary object(s) in '{_BEM_ZONE_COLL}' collection.")
    if all_warnings:
        msg += "  Warnings: " + "  |  ".join(all_warnings)
    return "FINISHED", msg


# --------------------------------------------------------------------------- #
# Colorize operators
# --------------------------------------------------------------------------- #

def _apply_colorize(context, compliance_mode):
    """Shared colorize logic. Returns FINISHED or CANCELLED string."""
    global _bim_bem_backup, _bim_bem_shading, _bim_bem_hidden
    tool, ue = _get_ifc_tools()
    if tool is None or tool.Ifc.get() is None:
        return "CANCELLED", "No IFC project loaded."
    model = tool.Ifc.get()
    scene = context.scene
    scene.bim_query_colorize_mode = 'compliance' if compliance_mode else 'ranking'

    for obj in scene.objects:
        if obj.name in _bim_bem_hidden:
            obj.hide_viewport = False
    _bim_bem_hidden = set()

    filters_coll = _active_filters(scene)
    enabled_types = {f.name for f in filters_coll if f.enabled}
    has_filters = len(filters_coll) > 0

    colored_objs = {}
    for item in scene.bim_query_spaces:
        if not item.has_result:
            continue
        try:
            entity = model.by_guid(item.global_id)
            obj = tool.Ifc.get_object(entity)
        except Exception:
            obj = None
        if obj is None:
            continue
        if not ((not has_filters) or (_item_group_key(item, scene) in enabled_types)):
            continue
        if compliance_mode:
            sv = _s_vorh(item, scene)
            sz = _space_szul(item, scene)
            if sv is not None and sz is not None:
                colored_objs[obj] = _VIRIDIS[0] if sv > sz else _VIRIDIS[-1]
        else:
            colored_objs[obj] = _wfr_to_color(_ranking_score(item, scene) * 100.0)

    if not colored_objs:
        return "CANCELLED", "No space objects found in the 3D viewport."

    if not scene.bim_query_viz_active:
        _bim_bem_backup = {o.name: tuple(o.color) for o in scene.objects if o.type == 'MESH'}

    for area in context.screen.areas:
        if area.type == 'VIEW_3D':
            shd = area.spaces[0].shading
            if not scene.bim_query_viz_active:
                _bim_bem_shading = {
                    'type':       shd.type,
                    'color_type': getattr(shd, 'color_type', 'MATERIAL'),
                }
            _set_view3d_shading(shd, 'SOLID', 'OBJECT')
            break

    space_set = set(colored_objs.keys())
    for obj, rgb in colored_objs.items():
        obj.color = (rgb[0], rgb[1], rgb[2], 1.0)
    for obj in scene.objects:
        if obj.type == 'MESH' and obj not in space_set:
            obj.color = (0.7, 0.7, 0.7, 0.1)

    scene.bim_query_viz_active = True
    return "FINISHED", f"Colored {len(colored_objs)} space(s)."


def _apply_colorize_heating(context):
    """Colorize spaces by heated / unheated condition. Returns (status, msg)."""
    global _bim_bem_backup, _bim_bem_shading, _bim_bem_hidden
    tool, _ = _get_ifc_tools()
    if tool is None or tool.Ifc.get() is None:
        return "CANCELLED", "No IFC project loaded."
    model = tool.Ifc.get()
    scene = context.scene
    scene.bim_query_colorize_mode = 'heating'

    for obj in scene.objects:
        if obj.name in _bim_bem_hidden:
            obj.hide_viewport = False
    _bim_bem_hidden = set()

    filters_coll = _active_filters(scene)
    enabled_types = {f.name for f in filters_coll if f.enabled}
    has_filters = len(filters_coll) > 0

    colored_objs = {}
    for item in scene.bim_query_spaces:
        if not item.has_result:
            continue
        if has_filters and _item_group_key(item, scene) not in enabled_types:
            continue
        try:
            entity = model.by_guid(item.global_id)
            obj = tool.Ifc.get_object(entity)
        except Exception:
            obj = None
        if obj is None:
            continue
        _c = _space_condition(item, scene)
        colored_objs[obj] = (_COLOR_HEATED if _c == "heated" else
                             _COLOR_LOW_HEATED if _c == "low_heated" else _COLOR_UNHEATED)

    if not colored_objs:
        return "CANCELLED", "No space objects found in the 3D viewport."

    if not scene.bim_query_viz_active:
        _bim_bem_backup = {o.name: tuple(o.color) for o in scene.objects if o.type == 'MESH'}

    for area in context.screen.areas:
        if area.type == 'VIEW_3D':
            shd = area.spaces[0].shading
            if not scene.bim_query_viz_active:
                _bim_bem_shading = {
                    'type':       shd.type,
                    'color_type': getattr(shd, 'color_type', 'MATERIAL'),
                }
            _set_view3d_shading(shd, 'SOLID', 'OBJECT')
            break

    space_set = set(colored_objs.keys())
    for obj, rgb in colored_objs.items():
        obj.color = (rgb[0], rgb[1], rgb[2], 1.0)
    for obj in scene.objects:
        if obj.type == 'MESH' and obj not in space_set:
            obj.color = (0.7, 0.7, 0.7, 0.1)

    scene.bim_query_viz_active = True
    return "FINISHED", f"Colored {len(colored_objs)} space(s) by heating condition."


class BIM_OT_colorize_heating(Operator):
    bl_idname = "bim_query.colorize_heating"
    bl_label = "Colorize by Heating Condition"
    bl_description = "Color spaces by thermal conditioning: orange = heated, blue = unheated"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        status, msg = _apply_colorize_heating(context)
        self.report({"INFO" if status == "FINISHED" else "WARNING"}, msg)
        return {status}


class BIM_OT_colorize_spaces(Operator):
    bl_idname = "bim_query.colorize_spaces"
    bl_label = "Colorize by Criticality"
    bl_description = "Color spaces by criticality ranking using viridis (higher = darker purple)"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        status, msg = _apply_colorize(context, compliance_mode=False)
        self.report({"INFO" if status == "FINISHED" else "WARNING"}, msg)
        return {status}


class BIM_OT_colorize_compliance(Operator):
    bl_idname = "bim_query.colorize_compliance"
    bl_label = "Colorize Pass / Fail"
    bl_description = "Color spaces by DIN 4108-2 compliance: dark purple = fail (S_vorh > S_zul), yellow = pass"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        status, msg = _apply_colorize(context, compliance_mode=True)
        self.report({"INFO" if status == "FINISHED" else "WARNING"}, msg)
        return {status}


class BIM_OT_reset_colors(Operator):
    bl_idname = "bim_query.reset_colors"
    bl_label = "Reset Colors"
    bl_description = "Restore original materials and switch back to Solid shading"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        global _bim_bem_backup, _bim_bem_shading, _bim_bem_hidden
        scene = context.scene
        for obj in scene.objects:
            if obj.name in _bim_bem_hidden:
                obj.hide_viewport = False
        _bim_bem_hidden = set()
        restored = 0
        for obj in scene.objects:
            if obj.type != 'MESH':
                continue
            if obj.name in _bim_bem_backup:
                obj.color = _bim_bem_backup[obj.name]
                restored += 1
            else:
                obj.color = (1.0, 1.0, 1.0, 1.0)
        _bim_bem_backup = {}
        orig_type  = _bim_bem_shading.get('type',       'SOLID')
        orig_color = _bim_bem_shading.get('color_type', 'MATERIAL')
        _bim_bem_shading = {}
        for area in context.screen.areas:
            if area.type == 'VIEW_3D':
                shd = area.spaces[0].shading
                _set_view3d_shading(shd, orig_type, orig_color)
                break
        scene.bim_query_viz_active = False
        scene.bim_color_applied = ""
        scene.bim_viz_follow = False
        _remove_bem_preview()
        scene.bim_bem_preview_summary = ""
        scene.bim_bem_preview_warnings = ""
        self.report({"INFO"}, f"Restored {restored} object colour(s).")
        return {"FINISHED"}


class BIM_OT_select_space(Operator):
    bl_idname = "bim_query.select_space"
    bl_label = "Select in Viewport"
    bl_description = "Select and highlight this space in the 3D viewport"
    bl_options = {"REGISTER", "UNDO"}

    global_id: StringProperty()

    def execute(self, context):
        tool, _ = _get_ifc_tools()
        if tool is None or tool.Ifc.get() is None:
            self.report({"WARNING"}, "No IFC project loaded.")
            return {"CANCELLED"}
        try:
            entity = tool.Ifc.get().by_guid(self.global_id)
            obj = tool.Ifc.get_object(entity)
        except Exception:
            obj = None
        if obj is None:
            self.report({"WARNING"}, "Object not found in viewport.")
            return {"CANCELLED"}
        bpy.ops.object.select_all(action='DESELECT')
        obj.select_set(True)
        context.view_layer.objects.active = obj
        return {"FINISHED"}


# --------------------------------------------------------------------------- #
# U-value operators
# --------------------------------------------------------------------------- #

class BIM_OT_query_u_values(Operator):
    bl_idname = "bim_query.query_u_values"
    bl_label = "Query U-Values"
    bl_description = "Read U-values from IFC model for all queried spaces (pset → layer calc → default)"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        scene = context.scene
        tool, ue = _get_ifc_tools()
        if tool is None or tool.Ifc.get() is None:
            self.report({"WARNING"}, "No IFC project loaded.")
            return {"CANCELLED"}
        if not scene.bim_query_spaces:
            self.report({"WARNING"}, "Query spaces in the Room List first.")
            return {"CANCELLED"}

        model = tool.Ifc.get()
        unit_scale = _get_unit_scale(model)
        defaults = {
            "Wall":   scene.bim_uval_default_wall,
            "Window": scene.bim_uval_default_window,
            "Door":   scene.bim_uval_default_door,
            "Roof":   scene.bim_uval_default_roof,
            "Floor":  scene.bim_uval_default_floor,
        }

        scene.bim_uval_results.clear()

        # Party walls (e.g. between row houses) border a heated neighbour, not
        # outdoor air: same detection as the simulation, computed once per run.
        np_mod, placement_mod = _get_geom_tools()
        party_cache = (_party_wall_cache(model, tool, ue, np_mod, placement_mod, unit_scale)
                       if scene.bim_bem_party_walls and np_mod is not None else None)
        n_party = 0

        for item in scene.bim_query_spaces:
            try:
                entity = model.by_guid(item.global_id)
            except Exception:
                continue

            res = scene.bim_uval_results.add()
            res.name = item.name
            res.long_name = item.long_name
            res.global_id = item.global_id

            party_gids = set()
            if party_cache is not None:
                try:
                    ev = _room_evidence(entity, model, tool, ue, np_mod, placement_mod, unit_scale)
                    _mark_party_walls(ev, entity, model, tool, ue, np_mod, placement_mod,
                                      unit_scale, cache=party_cache)
                    party_gids = {f["element"].GlobalId for f in ev["walls"] if f.get("party")}
                except Exception:
                    party_gids = set()

            for el, rel, kind in _space_envelope_elements(entity, ue):
                gid = el.GlobalId
                if kind in ("Window", "Door"):
                    area = _opening_quantity_area(el, ue, unit_scale)
                elif kind == "Wall":
                    area, _ = _wall_quantity_area(el, ue)
                else:
                    area, _ = _find_quantity(el, ue, ["GrossArea", "NetArea", "Area"])
                if area is None or float(area) <= 0.0:
                    continue
                area = float(area)

                if gid in party_gids:                 # listed, but no heat loss
                    elem = res.elements.add()
                    elem.name = getattr(el, "Name", None) or kind
                    elem.global_id, elem.kind, elem.area = gid, kind, area
                    elem.u_value, elem.u_source, elem.has_u = 0.0, "party wall", False
                    n_party += 1
                    continue

                u = _u_from_pset(el, ue, kind)
                source = "model"
                if u is None:
                    u = _u_from_layers(el, ue, unit_scale)
                    source = "calculated"
                if u is None:
                    u = defaults.get(kind)
                    source = "default"
                has_u = u is not None
                if has_u:
                    u = float(u)

                elem = res.elements.add()
                elem.name = getattr(el, "Name", None) or kind
                elem.global_id = gid
                elem.kind = kind
                elem.area = area
                elem.u_value = u if has_u else 0.0
                elem.u_source = source if has_u else "-"
                elem.has_u = has_u

                ua = area * u if has_u else 0.0
                from_m = 1 if source == "model" else 0
                if kind == "Wall":
                    res.wall_area += area
                    res.wall_ua += ua
                    res.wall_total += 1
                    res.wall_from_model += from_m
                elif kind == "Window":
                    res.window_area += area
                    res.window_ua += ua
                    res.window_total += 1
                    res.window_from_model += from_m
                elif kind == "Door":
                    res.door_area += area
                    res.door_ua += ua
                    res.door_total += 1
                    res.door_from_model += from_m
                elif kind == "Roof":
                    res.roof_area += area
                    res.roof_ua += ua
                elif kind == "Floor":
                    res.floor_area += area
                    res.floor_ua += ua

            res.h_t = (res.wall_ua + res.window_ua + res.door_ua
                       + res.roof_ua + res.floor_ua)
            res.a_envelope = (res.wall_area + res.window_area + res.door_area
                              + res.roof_area + res.floor_area)

            theta_int = _theta_int(_space_condition(item, scene))
            if theta_int is not None:
                res.phi_t = _phi_t(
                    res.h_t, res.a_envelope, theta_int, scene.bim_uval_theta_e,
                    scene.bim_uval_delta_u_wb if scene.bim_uval_wb_enabled else 0.0)
                res.has_phi_t = True

            res.has_result = True

        self.report({"INFO"}, f"U-values queried for {len(scene.bim_uval_results)} space(s)"
                              + (f", {n_party} party wall(s) excluded from H_T." if n_party else "."))
        _auto_visualise(context, "uvalues")
        return {"FINISHED"}


class BIM_OT_colorize_u_values(Operator):
    bl_idname = "bim_query.colorize_u_values"
    bl_label = "Colorize by U-value"
    bl_description = "Color envelope elements blue (low U, good) → red (high U, poor)"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        scene = context.scene
        tool, _ = _get_ifc_tools()
        if tool is None or tool.Ifc.get() is None:
            self.report({"WARNING"}, "No IFC project loaded.")
            return {"CANCELLED"}
        if not scene.bim_uval_results:
            self.report({"WARNING"}, "Run Query U-Values first.")
            return {"CANCELLED"}

        model = tool.Ifc.get()
        u_min = scene.bim_uval_color_min
        u_max = scene.bim_uval_color_max

        global _bim_bem_backup, _bim_bem_shading
        _bim_bem_backup = {}
        for area in context.screen.areas:
            if area.type == 'VIEW_3D':
                shd = area.spaces[0].shading
                _bim_bem_shading = {
                    'type': shd.type,
                    'color_type': getattr(shd, 'color_type', 'MATERIAL'),
                }
                _set_view3d_shading(shd, 'SOLID', 'OBJECT')
                break

        colored = 0
        for res in scene.bim_uval_results:
            for elem in res.elements:
                if not elem.has_u:
                    continue
                try:
                    entity = model.by_guid(elem.global_id)
                    obj = tool.Ifc.get_object(entity)
                except Exception:
                    continue
                if obj is None or obj.type != 'MESH':
                    continue
                if obj.name not in _bim_bem_backup:
                    _bim_bem_backup[obj.name] = tuple(obj.color)
                rgb = _u_color(elem.u_value, u_min, u_max)
                obj.color = (rgb[0], rgb[1], rgb[2], 1.0)
                colored += 1

        scene.bim_query_viz_active = True
        self.report({"INFO"}, f"Colored {colored} element(s) by U-value.")
        return {"FINISHED"}


# --------------------------------------------------------------------------- #
# UI: U-value calculator
# --------------------------------------------------------------------------- #

class BIM_UL_u_value_results(UIList):
    sort_by: EnumProperty(  # type: ignore[assignment]
        items=[
            ('name', "Name", "Sort by IFC Space Name"),
            ('h_t',  "H_T",  "Sort by H_T (Σ U·A), highest first"),
        ],
        default='name',
    )
    reverse: bpy.props.BoolProperty(name="Reverse", default=False)  # type: ignore[assignment]

    def draw_filter(self, context, layout):
        row = layout.row(align=True)
        row.prop(self, "filter_name", text="", icon="VIEWZOOM")
        row.prop(self, "use_filter_invert", text="", icon="ARROW_LEFTRIGHT")
        row2 = layout.row(align=True)
        row2.prop(self, "sort_by", expand=True)
        row2.prop(self, "reverse", text="", icon="SORT_DESC", toggle=True)

    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        # item is BIMQuerySpaceItem (data source = bim_query_spaces)
        st = _list_state['uval']
        st['n_drawn'] += 1
        st['scrollbar'] = st['n_drawn'] < st['n_visible']
        if self.layout_type in {'DEFAULT', 'COMPACT'}:
            label = item.name
            if item.long_name and item.long_name != item.name:
                label = f"{item.name} – {item.long_name}"
            h_t_str = ""
            for res in data.bim_uval_results:
                if res.global_id == item.global_id and res.has_result:
                    h_t_str = f"H_T = {res.h_t:.1f} W/K"
                    break
            row = layout.row(align=True)
            sel = row.operator("bim_query.select_space", text="", icon="RESTRICT_SELECT_OFF", emboss=False)
            sel.global_id = item.global_id
            sp = row.split(factor=0.55, align=True)
            sp.label(text=label, icon="MESH_PLANE")
            sp.label(text=h_t_str)
        elif self.layout_type == 'GRID':
            layout.label(text=item.name)

    def filter_items(self, context, data, propname):
        items = getattr(data, propname)  # BIMQuerySpaceItem list
        h_t_map = {res.global_id: res.h_t
                   for res in data.bim_uval_results if res.has_result}
        search = self.filter_name.lower() if self.filter_name else ""
        flt_flags = []
        for item in items:
            searchable = f"{item.name} {item.long_name}".lower()
            passes = not search or search in searchable
            flt_flags.append(self.bitflag_filter_item if passes else 0)
        if self.sort_by == 'h_t':
            sorted_indices = sorted(range(len(items)),
                                    key=lambda i: h_t_map.get(items[i].global_id, 0.0),
                                    reverse=True)
        else:
            sorted_indices = sorted(range(len(items)),
                                    key=lambda i: items[i].name)
        if self.reverse:
            sorted_indices = list(reversed(sorted_indices))
        flt_neworder = [0] * len(items)
        for display_pos, orig_idx in enumerate(sorted_indices):
            flt_neworder[orig_idx] = display_pos
        _list_state['uval']['n_visible'] = sum(1 for f in flt_flags if f)
        return flt_flags, flt_neworder


# --------------------------------------------------------------------------- #
# UI: room selector, space transformation, overheating
# --------------------------------------------------------------------------- #

class BIM_UL_query_spaces(UIList):
    sort_by: EnumProperty(
        items=[
            ('name',  "Name",  "Sort by IFC Space Name"),
            ('usage', "Usage", "Sort by usage type"),
            ('wfr',   "WFR%",  "Sort by window-to-floor ratio, highest first"),
        ],
        default='name',
    )
    reverse: bpy.props.BoolProperty(name="Reverse", default=False)

    def draw_filter(self, context, layout):
        row = layout.row(align=True)
        row.prop(self, "filter_name", text="", icon="VIEWZOOM")
        row.prop(self, "use_filter_invert", text="", icon="ARROW_LEFTRIGHT")
        row2 = layout.row(align=True)
        row2.prop(self, "sort_by", expand=True)
        row2.prop(self, "reverse", text="", icon="SORT_DESC", toggle=True)

    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        st = _list_state['query']
        st['n_drawn'] += 1
        st['scrollbar'] = st['n_drawn'] < st['n_visible']
        if self.layout_type in {"DEFAULT", "COMPACT"}:
            label = item.name
            if item.long_name and item.long_name != item.name:
                label = f"{item.name} - {item.long_name}"
            row = layout.row(align=True)
            sel = row.operator("bim_query.select_space", text="", icon="RESTRICT_SELECT_OFF", emboss=False)
            sel.global_id = item.global_id
            sp = row.split(factor=0.40, align=True)
            sp.label(text=label, icon="MESH_PLANE")
            sp2 = sp.split(factor=0.667, align=True)
            sp2.label(text=item.usage_type or "")
            wfr_col = sp2.row()
            wfr_col.alignment = "CENTER"
            wfr_col.label(text=f"{item.wfr * 100:.1f}%" if item.has_wfr else "")
        elif self.layout_type == "GRID":
            layout.label(text=item.name)

    def filter_items(self, context, data, propname):
        items = getattr(data, propname)
        filters_coll = _active_filters(context.scene)
        enabled_types = {f.name for f in filters_coll if f.enabled}
        has_filters = len(filters_coll) > 0
        group_by = getattr(context.scene, "bim_query_group_by", "usage")
        search = self.filter_name.lower() if self.filter_name else ""
        flt_flags = []
        for item in items:
            key = item.long_name if group_by == "longname" else item.usage_type
            passes = not has_filters or key in enabled_types
            if search:
                searchable = f"{item.name} {item.long_name} {item.usage_type}".lower()
                passes = passes and (search in searchable)
            flt_flags.append(self.bitflag_filter_item if passes else 0)
        if self.sort_by == 'wfr':
            sorted_indices = sorted(range(len(items)), key=lambda i: -items[i].wfr)
        elif self.sort_by == 'usage':
            sorted_indices = sorted(range(len(items)), key=lambda i: (items[i].usage_type, items[i].name))
        else:
            sorted_indices = sorted(range(len(items)), key=lambda i: items[i].name)
        if self.reverse:
            sorted_indices = list(reversed(sorted_indices))
        flt_neworder = [0] * len(items)
        for display_pos, orig_idx in enumerate(sorted_indices):
            flt_neworder[orig_idx] = display_pos
        _list_state['query']['n_visible'] = sum(1 for f in flt_flags if f)
        return flt_flags, flt_neworder


class BIM_UL_compliance(UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        st = _list_state['compliance']
        st['n_drawn'] += 1
        st['scrollbar'] = st['n_drawn'] < st['n_visible']
        if self.layout_type in {"DEFAULT", "COMPACT"}:
            scene = context.scene
            sv = _s_vorh(item, scene)
            sz = _space_szul(item, scene)
            full_name = item.name or "(unnamed)"
            if item.long_name and item.long_name != item.name:
                full_name = f"{item.name} – {item.long_name}"

            row = layout.row(align=True)
            sel = row.operator("bim_query.select_space", text="", icon="RESTRICT_SELECT_OFF", emboss=False)
            sel.global_id = item.global_id

            if sv is None or sz is None:
                row.label(text=full_name, icon="QUESTION")
                return

            delta = sv - sz
            fail = delta > 0
            sp = row.split(factor=0.45, align=True)
            sp.label(text=full_name, icon="CANCEL" if fail else "CHECKMARK")
            sp2 = sp.split(factor=0.333, align=True)
            vc = sp2.row()
            vc.alignment = "CENTER"
            vc.label(text=f"{sv:.3f}")
            sp3 = sp2.split(factor=0.50, align=True)
            vc = sp3.row()
            vc.alignment = "CENTER"
            vc.label(text=f"{sz:.3f}")
            vc = sp3.row()
            vc.alignment = "CENTER"
            vc.label(text=f"{'+'if delta > 0 else ''}{delta:.3f}")
        elif self.layout_type == "GRID":
            layout.label(text=item.name)

    def filter_items(self, context, data, propname):
        items = getattr(data, propname)
        scene = context.scene
        filters_coll = _active_filters(scene)
        enabled_types = {f.name for f in filters_coll if f.enabled}
        has_filters = len(filters_coll) > 0

        flt_flags = []
        for item in items:
            visible = (not has_filters or _item_group_key(item, scene) in enabled_types) and item.has_result
            flt_flags.append(self.bitflag_filter_item if visible else 0)

        # Sort: failing rooms first (largest positive delta), then passing
        def sort_key(i):
            item = items[i]
            sv = _s_vorh(item, scene)
            sz = _space_szul(item, scene)
            if sv is None or sz is None:
                return (2, 0.0)
            d = sv - sz
            return (0 if d > 0 else 1, -d)

        sorted_indices = sorted(range(len(items)), key=sort_key)
        flt_neworder = [0] * len(items)
        for display_pos, orig_idx in enumerate(sorted_indices):
            flt_neworder[orig_idx] = display_pos
        _list_state['compliance']['n_visible'] = sum(1 for f in flt_flags if f)
        return flt_flags, flt_neworder


def _draw_value(layout, label, has, value, fmt="{:.2f}", suffix=""):
    row = layout.row()
    row.label(text=label)
    row.label(text=(fmt.format(value) + suffix) if has else "n/a")


# Per-list state: filter_items writes n_visible; draw_item counts n_drawn.
# The panel reads scrollbar (set by the previous frame's draw pass) so the
# header width is always correct one frame after any list-height change.
_list_state = {
    'query':      {'n_visible': 0, 'n_drawn': 0, 'scrollbar': False},
    'compliance': {'n_visible': 0, 'n_drawn': 0, 'scrollbar': False},
    'transform':  {'n_visible': 0, 'n_drawn': 0, 'scrollbar': False},
    'uval':       {'n_visible': 0, 'n_drawn': 0, 'scrollbar': False},
}


def _header_row(layout, context, scrollbar_needed):
    """Return a row inset to match template_list item width.

    template_list draws its own inner frame (~5 px each side at scale 1).
    We compensate for:
      - left inset  : 5 px  (template_list left border)
      - right inset : 5 px  (template_list right border)
      - scroll      : 20 px (UI_UNIT_X, only when scrollbar is present)
    All values scale with ui_scale and are derived from the actual region width.
    """
    try:
        ui_scale  = context.preferences.system.ui_scale
        region_w  = context.region.width
        padding   = round(30 * ui_scale)   # sidebar panel + parent-box borders
        content_w = max(1, region_w - padding)
        inset_w   = round(5 * ui_scale)    # template_list border on each side
        scroll_w  = round(20 * ui_scale) if scrollbar_needed else 0

        # --- left spacer -------------------------------------------------
        left_f     = max(0.001, min(0.05, inset_w / content_w))
        left_split = layout.split(factor=left_f, align=True)
        left_split.label(text="")          # consume left column as silent spacer

        # --- content + right spacer (inset + optional scroll) ------------
        remain_w  = max(1, (1.0 - left_f) * content_w)
        right_f   = max(0.80, min(0.999, (remain_w - inset_w - scroll_w) / remain_w))
        return left_split.split(factor=right_f, align=True).row(align=True)

    except Exception:
        return layout.row(align=True)


# --------------------------------------------------------------------------- #
# BEM readiness check: results, operators, panel
# --------------------------------------------------------------------------- #

_SEVERITY_ICONS = {"error": "CANCEL", "warning": "ERROR", "info": "INFO"}

# Short names of the requirements for the compact overview (full text: findings).
_REQ_SHORT = {
    "spaces_listed": "Spaces listed", "ifc_schema": "IFC4",
    "space_boundaries": "Space boundaries", "boundary_geometry": "Boundary geometry",
    "boundary_side": "Int./ext. flag", "second_level": "2nd-level bound.",
    "envelope_construction": "U or layers", "layer_thickness": "Layer thickness",
    "material_lambda": "λ of materials", "material_density": "ρ of materials",
    "material_heat_capacity": "c of materials", "window_u": "U of windows",
    "window_g": "g of windows", "zone_assignment": "Spaces in zones",
    "zone_profile": "Zone profiles", "climate_file": "EPW file",
    "climate_location": "Station distance",
}


class BIMBemFinding(PropertyGroup):
    """One finding of the BEM readiness check (see section 4)."""
    req_id: StringProperty()    # type: ignore[assignment]
    severity: StringProperty()  # type: ignore[assignment]  # error / warning / info
    area: StringProperty()      # type: ignore[assignment]
    text: StringProperty()      # type: ignore[assignment]  # what the requirement asks for
    fix: StringProperty()       # type: ignore[assignment]  # how to resolve it
    subject: StringProperty()   # type: ignore[assignment]  # space, element or material name
    message: StringProperty()   # type: ignore[assignment]
    guids: StringProperty()     # type: ignore[assignment]  # comma-separated GlobalIds


class BIM_OT_check_bem_readiness(Operator):
    bl_idname = "bim_query.check_bem_readiness"
    bl_label = "Run BEM Readiness Check"
    bl_description = ("Check whether the spaces in the room list carry all data an "
                      "EnergyPlus model needs (geometry, constructions, zones)")
    bl_options = {"REGISTER"}

    def execute(self, context):
        scene = context.scene
        tool, ue = _get_ifc_tools()
        if tool is None or tool.Ifc.get() is None:
            self.report({"WARNING"}, "No IFC project loaded.")
            return {"CANCELLED"}
        model = tool.Ifc.get()
        spaces = []
        for item in scene.bim_query_spaces:
            try:
                spaces.append(model.by_guid(item.global_id))
            except Exception:
                pass
        np_mod, placement_mod = _get_geom_tools()
        ctx = {"model": model, "ue": ue, "spaces": spaces,
               "unit_scale": _get_unit_scale(model), "np": np_mod, "placement": placement_mod,
               "climate": _scene_climate(scene)}

        findings = _run_readiness_check("energyplus", ctx)
        scene.bim_bem_findings.clear()
        for f in findings:
            row = scene.bim_bem_findings.add()
            row.req_id, row.severity, row.area = f["id"], f["severity"], f["area"]
            row.text, row.fix = f["text"], f["fix"]
            row.subject, row.message = f["subject"], f["message"]
            row.guids = ",".join(f["guids"])
        scene.bim_bem_finding_index = 0
        scene.bim_bem_checked = True
        _store_fill_items(scene, _fill_candidates(ctx))

        counts, ready = _readiness_summary(findings)
        self.report({"INFO"} if ready else {"WARNING"},
                    f"BEM readiness: {counts['error']} error(s), {counts['warning']} warning(s), "
                    f"{counts['info']} note(s).")
        _auto_visualise(context, "readiness")
        return {"FINISHED"}


class BIM_OT_select_elements(Operator):
    bl_idname = "bim_query.select_elements"
    bl_label = "Select Elements"
    bl_description = "Select the elements of this finding in the 3D viewport"
    bl_options = {"REGISTER", "UNDO"}

    guids: StringProperty()  # type: ignore[assignment]  # comma-separated

    def execute(self, context):
        tool, _ = _get_ifc_tools()
        if tool is None or tool.Ifc.get() is None:
            self.report({"WARNING"}, "No IFC project loaded.")
            return {"CANCELLED"}
        model = tool.Ifc.get()
        objs = []
        for gid in filter(None, self.guids.split(",")):
            try:
                obj = tool.Ifc.get_object(model.by_guid(gid))
            except Exception:
                obj = None
            if obj is not None and obj.visible_get():
                objs.append(obj)
        if not objs:
            self.report({"WARNING"}, "None of these elements is visible in the viewport "
                                     "(spaces may need 'Make Spaces Available').")
            return {"CANCELLED"}
        bpy.ops.object.select_all(action='DESELECT')
        for obj in objs:
            obj.select_set(True)
        context.view_layer.objects.active = objs[0]
        self.report({"INFO"}, f"Selected {len(objs)} element(s).")
        return {"FINISHED"}


def _readiness_element_data(scene):
    """Per-element findings from the stored check results:
    {GlobalId: {"worst", "count"}}."""
    return _findings_per_element(
        (f.severity, f.guids.split(",")) for f in scene.bim_bem_findings)


def _apply_colorize_readiness(context):
    """Colour checked spaces and envelope elements by readiness.  Returns (status, msg)."""
    global _bim_bem_backup, _bim_bem_shading, _bim_bem_hidden
    tool, ue = _get_ifc_tools()
    if tool is None or tool.Ifc.get() is None:
        return "CANCELLED", "No IFC project loaded."
    scene = context.scene
    if not scene.bim_bem_checked:
        return "CANCELLED", "Run the BEM readiness check first."
    model = tool.Ifc.get()

    for obj in scene.objects:
        if obj.name in _bim_bem_hidden:
            obj.hide_viewport = False
    _bim_bem_hidden = set()

    # Everything the check looked at: listed spaces and their envelope elements.
    checked = set()
    for item in scene.bim_query_spaces:
        try:
            space = model.by_guid(item.global_id)
        except Exception:
            continue
        checked.add(space.GlobalId)
        for el, _rel, _kind in _space_envelope_elements(space, ue):
            checked.add(el.GlobalId)

    per = _readiness_element_data(scene)
    n_max = max((d["count"] for d in per.values()), default=0)
    by_count = scene.bim_bem_colorize_by == 'count'

    colored_objs = {}
    for gid in checked | set(per):
        try:
            obj = tool.Ifc.get_object(model.by_guid(gid))
        except Exception:
            obj = None
        if obj is None or obj.type != 'MESH':
            continue
        data = per.get(gid)
        if by_count:
            colored_objs[obj] = _count_color(data["count"] if data else 0, n_max)
        else:
            colored_objs[obj] = _READINESS_COLORS[data["worst"] if data else "ok"]

    if not colored_objs:
        return "CANCELLED", "None of the checked elements is in the 3D viewport."

    if not scene.bim_query_viz_active:
        _bim_bem_backup = {o.name: tuple(o.color) for o in scene.objects if o.type == 'MESH'}

    for area in context.screen.areas:
        if area.type == 'VIEW_3D':
            shd = area.spaces[0].shading
            if not scene.bim_query_viz_active:
                _bim_bem_shading = {
                    'type':       shd.type,
                    'color_type': getattr(shd, 'color_type', 'MATERIAL'),
                }
            _set_view3d_shading(shd, 'SOLID', 'OBJECT')
            break

    for obj, rgb in colored_objs.items():
        obj.color = (rgb[0], rgb[1], rgb[2], 1.0)
    for obj in scene.objects:
        if obj.type == 'MESH' and obj not in colored_objs:
            obj.color = (0.7, 0.7, 0.7, 0.1)

    scene.bim_query_colorize_mode = 'readiness'
    scene.bim_query_viz_active = True
    return "FINISHED", f"Colored {len(colored_objs)} element(s) by BEM readiness."


def _on_readiness_colorize_by_change(self, context):
    """Re-colour straight away when the mode is switched while the view is active."""
    if context.scene.bim_query_viz_active and context.scene.bim_query_colorize_mode == 'readiness':
        _apply_colorize_readiness(context)


class BIM_OT_colorize_readiness(Operator):
    bl_idname = "bim_query.colorize_readiness"
    bl_label = "Colorize by Readiness"
    bl_description = ("Colour the checked spaces and envelope elements by their worst finding "
                      "or by the number of missing items (green = complete)")
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        status, msg = _apply_colorize_readiness(context)
        self.report({"INFO" if status == "FINISHED" else "WARNING"}, msg)
        return {status}


class BIM_UL_bem_findings(UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        # Same layout as the other lists: select button left, status icon right.
        row = layout.row(align=True)
        if item.guids:
            op = row.operator("bim_query.select_elements", text="",
                              icon="RESTRICT_SELECT_OFF", emboss=False)
            op.guids = item.guids
        else:
            row.label(text="", icon="BLANK1")
        row.label(text=f"{item.subject}: {item.message}")
        row.label(text="", icon=_SEVERITY_ICONS.get(item.severity, "DOT"))


def _draw_wrapped(layout, text, width=48):
    import textwrap
    col = layout.column(align=True)
    for line in textwrap.wrap(text, width) or [""]:
        col.label(text=line)


# --------------------------------------------------------------------------- #
# Filling in missing data (milestone 2)
# --------------------------------------------------------------------------- #
# The readiness check fills scene.bim_bem_fill_items (one row per material or
# element type with missing values).  The user enters values, takes them from
# the material library, or keeps the defaults; "Write to IFC" then fills them
# into the model via section 3, never overwriting existing values.

_FILL_CATEGORIES = (
    ('material', "Materials",       "Envelope materials missing λ, ρ or c"),
    ('opening',  "Windows & Doors", "Windows and doors missing U or g"),
    ('opaque',   "Opaque Elements", "Walls, roofs and floors with neither U-value nor layers"),
)

_fill_programmatic = [False]   # True while the add-on itself sets a value


def _mark_user(field):
    """Update callback: a value typed by the user gets the source "user"."""
    def update(self, context):
        if not _fill_programmatic[0]:
            setattr(self, "src_" + field, "user")
    return update


def _set_fill_value(item, field, value, source):
    _fill_programmatic[0] = True
    try:
        setattr(item, "val_" + field, value)
        setattr(item, "src_" + field, source)
    finally:
        _fill_programmatic[0] = False


class BIMBemFillItem(PropertyGroup):
    """One material or element type with values to fill in."""
    category: StringProperty()  # type: ignore[assignment]  # material / opening / opaque
    target_id: IntProperty()    # type: ignore[assignment]  # IFC entity id the values go to
    name: StringProperty()      # type: ignore[assignment]
    kind: StringProperty()      # type: ignore[assignment]  # Material / Wall / Window / ...
    guids: StringProperty()     # type: ignore[assignment]  # affected elements, comma-separated

    need_lambda: BoolProperty()         # type: ignore[assignment]
    need_density: BoolProperty()        # type: ignore[assignment]
    need_heat_capacity: BoolProperty()  # type: ignore[assignment]
    need_u: BoolProperty()              # type: ignore[assignment]
    need_g: BoolProperty()              # type: ignore[assignment]

    val_lambda: FloatProperty(name="λ [W/(m·K)]", min=0.0, precision=3, step=1,
                              update=_mark_user("lambda"))  # type: ignore[assignment]
    val_density: FloatProperty(name="ρ [kg/m³]", min=0.0, precision=0, step=100,
                               update=_mark_user("density"))  # type: ignore[assignment]
    val_heat_capacity: FloatProperty(name="c [J/(kg·K)]", min=0.0, precision=0, step=100,
                                     update=_mark_user("heat_capacity"))  # type: ignore[assignment]
    val_u: FloatProperty(name="U [W/(m²·K)]", min=0.0, precision=2, step=1,
                         update=_mark_user("u"))  # type: ignore[assignment]
    val_g: FloatProperty(name="g [–]", min=0.0, max=1.0, precision=2, step=1,
                         update=_mark_user("g"))  # type: ignore[assignment]

    src_lambda: StringProperty()         # type: ignore[assignment]
    src_density: StringProperty()        # type: ignore[assignment]
    src_heat_capacity: StringProperty()  # type: ignore[assignment]
    src_u: StringProperty()              # type: ignore[assignment]
    src_g: StringProperty()              # type: ignore[assignment]


def _fill_needed(item):
    return [f for f in _FILL_FIELDS if getattr(item, "need_" + f)]


def _fill_ready(item):
    """Fields of *item* that have a plausible value and can be written."""
    return [f for f in _fill_needed(item) if _fill_value_ok(f, getattr(item, "val_" + f))]


def _fill_default(scene, kind, field):
    """Default for a window/door/opaque field, from the existing panel settings."""
    if field == "g":
        return scene.bim_project_g_value
    if field == "u":
        return {"Wall": scene.bim_uval_default_wall, "Roof": scene.bim_uval_default_roof,
                "Floor": scene.bim_uval_default_floor, "Window": scene.bim_uval_default_window,
                "Door": scene.bim_uval_default_door}.get(kind)
    return None


def _store_fill_items(scene, candidates):
    """Replace the fill list with *candidates*, keeping values the user already
    entered for the same target and prefilling defaults / library matches."""
    kept = {}
    for it in scene.bim_bem_fill_items:
        for f in _FILL_FIELDS:
            if getattr(it, "src_" + f):
                kept[(it.target_id, f)] = (getattr(it, "val_" + f), getattr(it, "src_" + f))
    library = _load_library("materials")
    scene.bim_bem_fill_items.clear()
    for c in candidates:
        it = scene.bim_bem_fill_items.add()
        it.category, it.target_id = c["category"], c["target"].id()
        it.name, it.kind, it.guids = c["name"], c["kind"], ",".join(c["guids"])
        for f in c["missing"]:
            setattr(it, "need_" + f, True)
        match = _library_match(library, c["name"]) if c["category"] == "material" else None
        for f in c["missing"]:
            if (it.target_id, f) in kept:
                _set_fill_value(it, f, *kept[(it.target_id, f)])
            elif match and match[1].get(f) is not None:
                _set_fill_value(it, f, float(match[1][f]), _library_source(*match))
            elif _fill_default(scene, c["kind"], f) is not None:
                _set_fill_value(it, f, _fill_default(scene, c["kind"], f), "default")
    scene.bim_bem_fill_index = 0


class BIM_OT_write_missing_data(Operator):
    bl_idname = "bim_query.write_missing_data"
    bl_label = "Write to IFC"
    bl_description = ("Fill the entered values into the IFC model. Existing values are never "
                      "overwritten; every written value is marked with its source")
    bl_options = {"REGISTER"}

    only_active: BoolProperty(default=False)  # type: ignore[assignment]

    def execute(self, context):
        scene = context.scene
        tool, ue = _get_ifc_tools()
        if tool is None or tool.Ifc.get() is None:
            self.report({"WARNING"}, "No IFC project loaded.")
            return {"CANCELLED"}
        import ifcopenshell.api.pset as pset_api
        model = tool.Ifc.get()
        items = list(scene.bim_bem_fill_items)
        if self.only_active:
            idx = scene.bim_bem_fill_index
            items = [items[idx]] if 0 <= idx < len(items) else []

        written, skipped, failed = 0, 0, []
        for it in items:
            fields = _fill_ready(it)
            skipped += len(_fill_needed(it)) - len(fields)
            if not fields:
                continue
            try:
                entity = model.by_id(it.target_id)
            except Exception:
                failed.append(it.name)
                continue
            values = {f: getattr(it, "val_" + f) for f in fields}
            props_to_field = {_FILL_FIELDS[f][3]: f for f in fields}
            for pset_name, props in _fill_psets(entity, values).items():
                sources = {p: getattr(it, "src_" + props_to_field[p]) or "user" for p in props}
                try:
                    written += len(_fill_missing_props(model, ue, pset_api, entity,
                                                       pset_name, props, sources))
                except Exception as exc:
                    failed.append(f"{it.name} ({exc})")

        msg = f"Wrote {written} value(s) to the IFC."
        if skipped:
            msg += f" {skipped} empty or implausible value(s) skipped."
        if failed:
            msg += " Failed: " + "; ".join(failed[:3])
        bpy.ops.bim_query.check_bem_readiness()
        self.report({"WARNING"} if failed else {"INFO"},
                    msg + " Save the project in Bonsai to keep the changes.")
        return {"FINISHED"}


class BIM_OT_remove_filled_data(Operator):
    bl_idname = "bim_query.remove_filled_data"
    bl_label = "Remove Filled Values"
    bl_description = ("Remove every value BIM to BEM has filled into the IFC model "
                      "(as recorded in BIMtoBEM_DataSource). Original values are not touched")
    bl_options = {"REGISTER"}

    def invoke(self, context, event):
        return context.window_manager.invoke_confirm(self, event)

    def execute(self, context):
        tool, ue = _get_ifc_tools()
        if tool is None or tool.Ifc.get() is None:
            self.report({"WARNING"}, "No IFC project loaded.")
            return {"CANCELLED"}
        import ifcopenshell.api.pset as pset_api
        model = tool.Ifc.get()
        removed = 0
        for entity in list(_entities_with_filled_props(model)):
            removed += _remove_filled_props(model, ue, pset_api, entity)
        if context.scene.bim_bem_checked:
            bpy.ops.bim_query.check_bem_readiness()
        self.report({"INFO"}, f"Removed {removed} filled value(s). "
                              "Save the project in Bonsai to keep the changes.")
        return {"FINISHED"}


_library_enum_items = []   # keeps the dynamic enum strings alive (Blender requirement)


def _library_material_items(self, context):
    library = _load_library("materials")
    _library_enum_items[:] = [
        (key, key, "  ".join(f"{_FILL_FIELDS[f][0]} {entry[f]}" for f in _MATERIAL_FIELDS
                             if entry.get(f) is not None))
        for key, entry in sorted(library.items())
    ] or [("NONE", "(library is empty)", "Save materials to the library first")]
    return _library_enum_items


class BIM_OT_apply_library_material(Operator):
    bl_idname = "bim_query.apply_library_material"
    bl_label = "Apply"
    bl_description = "Take the missing values of the selected material from the library entry"
    bl_options = {"REGISTER"}

    def execute(self, context):
        scene = context.scene
        idx = scene.bim_bem_fill_index
        if not (0 <= idx < len(scene.bim_bem_fill_items)):
            return {"CANCELLED"}
        it = scene.bim_bem_fill_items[idx]
        entry = _load_library("materials").get(scene.bim_bem_library_choice)
        if not entry:
            self.report({"WARNING"}, "Choose a library entry first.")
            return {"CANCELLED"}
        applied = 0
        for f in _fill_needed(it):
            if f in _MATERIAL_FIELDS and entry.get(f) is not None:
                _set_fill_value(it, f, float(entry[f]),
                                _library_source(scene.bim_bem_library_choice, entry))
                applied += 1
        self.report({"INFO"}, f"Applied {applied} value(s) from '{scene.bim_bem_library_choice}'.")
        return {"FINISHED"}


class BIM_OT_save_library_material(Operator):
    bl_idname = "bim_query.save_library_material"
    bl_label = "Save to Library"
    bl_description = ("Store the entered λ, ρ and c of the selected material in your material "
                      "library under its name, to reuse them in other projects")
    bl_options = {"REGISTER"}

    def execute(self, context):
        scene = context.scene
        idx = scene.bim_bem_fill_index
        if not (0 <= idx < len(scene.bim_bem_fill_items)):
            return {"CANCELLED"}
        it = scene.bim_bem_fill_items[idx]
        values = {f: getattr(it, "val_" + f) for f in _MATERIAL_FIELDS
                  if getattr(it, "need_" + f) and _fill_value_ok(f, getattr(it, "val_" + f))}
        if not values:
            self.report({"WARNING"}, "Enter plausible values first.")
            return {"CANCELLED"}
        library = _load_user_library("materials")
        entry = library.setdefault(it.name, {})
        entry.update(values)
        entry.setdefault("source", "entered by user")
        path = _save_library("materials", library)
        self.report({"INFO"}, f"Saved '{it.name}' to {path}")
        return {"FINISHED"}


class BIM_UL_bem_fill_items(UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        row = layout.row(align=True)
        op = row.operator("bim_query.select_elements", text="",
                          icon="RESTRICT_SELECT_OFF", emboss=False)
        op.guids = item.guids
        n = len(item.guids.split(",")) if item.guids else 0
        row.label(text=f"{item.name}" + (f"  ({n}×)" if n > 1 else ""))
        labels = " ".join(_FILL_FIELDS[f][0] for f in _fill_needed(item))
        complete = len(_fill_ready(item)) == len(_fill_needed(item))
        row.label(text=labels, icon="CHECKMARK" if complete else "ERROR")

    def filter_items(self, context, data, propname):
        items = getattr(data, propname)
        tab = context.scene.bim_bem_fill_tab
        flags = [self.bitflag_filter_item if it.category == tab else 0 for it in items]
        order = sorted(range(len(items)), key=lambda i: items[i].name.lower())
        neworder = [0] * len(items)
        for pos, i in enumerate(order):
            neworder[i] = pos
        return flags, neworder


class BIM_PT_bem_fill(Panel):
    bl_label = "Fill In Missing Data"
    bl_idname = "BIM_PT_bem_fill"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "BIM to BEM"
    bl_parent_id = "BIM_PT_bem_readiness"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        if not scene.bim_bem_checked:
            layout.label(text="Run the BEM readiness check first.")
            return
        items = scene.bim_bem_fill_items
        layout.row().prop(scene, "bim_bem_fill_tab", expand=True)
        in_tab = [it for it in items if it.category == scene.bim_bem_fill_tab]
        if not in_tab:
            layout.label(text="Nothing missing here.", icon="CHECKMARK")
        else:
            layout.template_list("BIM_UL_bem_fill_items", "", scene, "bim_bem_fill_items",
                                 scene, "bim_bem_fill_index", rows=4)
            idx = scene.bim_bem_fill_index
            if 0 <= idx < len(items) and items[idx].category == scene.bim_bem_fill_tab:
                self._draw_detail(layout, scene, items[idx])

        ready = sum(len(_fill_ready(it)) for it in items)
        row = layout.row(align=True)
        row.operator("bim_query.write_missing_data", text="Write Selected",
                     icon="EXPORT").only_active = True
        row.operator("bim_query.write_missing_data", text=f"All ({ready})").only_active = False
        row.operator("bim_query.remove_filled_data", text="", icon="TRASH")

    @staticmethod
    def _draw_detail(layout, scene, it):
        box = layout.box()
        col = box.column(align=True)
        n = len(it.guids.split(",")) if it.guids else 0
        col.label(text=f"{it.name}  ({n} element(s))",
                  icon="MATERIAL" if it.category == "material" else "MESH_CUBE")
        for f in _fill_needed(it):
            split = col.split(factor=0.62, align=True)
            sub = split.row(align=True)
            sub.alert = not _fill_value_ok(f, getattr(it, "val_" + f))
            sub.prop(it, "val_" + f)
            src = split.row()
            src.scale_y = 0.85
            src.label(text=getattr(it, "src_" + f) or "not set")
        if it.category == "material":
            lib = box.row(align=True)
            lib.prop(scene, "bim_bem_library_choice", text="")
            lib.operator("bim_query.apply_library_material")
            lib.operator("bim_query.save_library_material", text="", icon="BOOKMARKS")


# --------------------------------------------------------------------------- #
# Climate and usage profiles (milestone 3)
# --------------------------------------------------------------------------- #

def _on_epw_change(self, context):
    """Read the EPW header when the file path changes; cache it as JSON on the scene."""
    import json
    scene = context.scene
    scene.bim_bem_climate_json = ""
    path = bpy.path.abspath(scene.bim_bem_epw_path) if scene.bim_bem_epw_path else ""
    if not path:
        return
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            climate = _parse_epw_location(f.readline())
    except OSError:
        climate = None
    if climate:
        scene.bim_bem_climate_json = json.dumps(climate)


def _scene_climate(scene):
    """Parsed EPW location of the chosen weather file, or None."""
    import json
    try:
        return json.loads(scene.bim_bem_climate_json) if scene.bim_bem_climate_json else None
    except ValueError:
        return None


def _group_profile(group, library):
    """(profile name, "chosen" / "suggested") for a usage group, or (None, None)."""
    if group.profile and group.profile in library:
        return group.profile, "chosen"
    match = _library_match(library, group.name)
    return (match[0], "suggested") if match else (None, None)


def _write_climate_and_profiles(context):
    """Write the climate record to the IfcSite and a usage profile to every
    BIM-to-BEM zone.  Returns (number of zones written, list of messages)."""
    import os
    scene = context.scene
    tool, ue = _get_ifc_tools()
    if tool is None or tool.Ifc.get() is None:
        return 0, ["No IFC project loaded."]
    import ifcopenshell.api.pset as pset_api
    model = tool.Ifc.get()
    messages = []

    climate = _scene_climate(scene)
    sites = model.by_type("IfcSite")
    if climate and sites:
        _set_own_pset(model, ue, pset_api, sites[0], _CLIMATE_PSET,
                      _climate_pset_values(climate, os.path.basename(scene.bim_bem_epw_path)))
    elif climate:
        messages.append("No IfcSite in the model; climate not written.")

    library = _load_library("usage_profiles")
    groups = {g.name: g for g in _active_filters(scene)}
    items = {it.global_id: it for it in scene.bim_query_spaces}
    written = 0
    for zone in _bem_zones(model):
        spaces = _zone_members(zone)
        if not spaces:
            messages.append(f"{zone.Name}: no spaces assigned.")
            continue
        # Usage group and floor area per member space.  The group comes from the
        # IFC itself, so zones work even if their spaces are not in the room list.
        weighted = []
        for s in spaces:
            it = items.get(s.GlobalId)
            key = _item_group_key(it, scene) if it else _ifc_group_key(s, scene)
            area = it.net_floor_area if it and it.net_floor_area > 0 else 1.0
            weighted.append((key, area))
        key = _dominant(weighted)
        condition = _dominant((_group_condition(scene, k), a) for k, a in weighted)
        if condition == "unheated":
            name, assignment = _UNHEATED_PROFILE, "suggested"
        elif key in groups:
            name, assignment = _group_profile(groups[key], library)
        else:
            match = _library_match(library, key)
            name, assignment = (match[0], "suggested") if match else (None, None)
        if name is None:
            messages.append(f"{zone.Name}: no profile matches usage '{key or '(none)'}' - "
                            "choose one in Climate & Usage.")
            continue
        profile = library[name]
        values = _profile_pset_values(name, profile, condition,
                                      _library_source(name, profile), assignment)
        for pset_name, props in values.items():
            _set_own_pset(model, ue, pset_api, zone, pset_name, props)
        written += 1
    return written, messages


_profile_enum_items = []   # keeps the dynamic enum strings alive (Blender requirement)


def _profile_items(self, context):
    library = _load_library("usage_profiles")
    _profile_enum_items[:] = [(k, k, _profile_summary(v)) for k, v in sorted(library.items())]
    return _profile_enum_items


def _profile_summary(p):
    def fmt(v, unit):
        return "–" if v is None else f"{v:g} {unit}"
    gains = sum((p.get(k) or 0.0) for k in ("people_gain", "equipment_gain", "lighting_gain"))
    return (f"Heat {fmt(p.get('heating_setpoint'), '°C')}, cool {fmt(p.get('cooling_setpoint'), '°C')}, "
            f"{p.get('occupancy_start', 0):g}-{p.get('occupancy_end', 0):g} h {p.get('occupancy_days', '')}, "
            f"gains {gains:g} W/m², {fmt(p.get('air_change_rate'), '1/h')}")


class BIM_OT_choose_usage_profile(Operator):
    bl_idname = "bim_query.choose_usage_profile"
    bl_label = "Choose Usage Profile"
    bl_description = "Choose the usage profile for this usage group"
    bl_options = {"REGISTER", "UNDO"}
    bl_property = "profile"

    group_name: StringProperty()  # type: ignore[assignment]
    profile: EnumProperty(items=_profile_items)  # type: ignore[assignment]

    def invoke(self, context, event):
        context.window_manager.invoke_search_popup(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        for g in _active_filters(context.scene):
            if g.name == self.group_name:
                g.profile = self.profile
                return {"FINISHED"}
        return {"CANCELLED"}


class BIM_OT_write_climate_profiles(Operator):
    bl_idname = "bim_query.write_climate_profiles"
    bl_label = "Write Climate & Profiles to IFC"
    bl_description = ("Write the weather station to the IfcSite and the usage profile of every "
                      "BIM-to-BEM zone to the IfcZone (BIMtoBEM_UsageProfile and "
                      "Pset_SpaceThermalRequirements)")
    bl_options = {"REGISTER"}

    def execute(self, context):
        written, messages = _write_climate_and_profiles(context)
        if context.scene.bim_bem_checked:
            bpy.ops.bim_query.check_bem_readiness()
        msg = f"Wrote profiles to {written} zone(s)."
        if messages:
            msg += f" {len(messages)} skipped: " + " ".join(messages[:3])
            for m in messages:
                print("BIM to BEM:", m)      # full list in the system console
        self.report({"WARNING"} if messages else {"INFO"},
                    msg + " Save the project in Bonsai to keep the changes.")
        _auto_visualise(context, None)
        return {"FINISHED"}


# --------------------------------------------------------------------------- #
# EnergyPlus room geometry (milestone 4a)
# --------------------------------------------------------------------------- #
# One geometry pipeline, two consumers: a room is simulated as its own zone
# within the user's zoning, and its surfaces come from the same _zone_footprint
# that builds the Blender zone objects - so the selected standard's boundary
# placement and the data-quality corrections apply unchanged.

def _room_evidence(space, model, tool, ue, np_mod, placement_mod, unit_scale,
                   frame_override=None, doors_glazed=True, frame_default=0.3):
    """What lies behind each boundary of *space*, in world metres, for
    _room_surface_model: wall inner faces, exterior windows/doors, floor and
    ceiling.  Uses the zone code's rules: a wall is exterior only when
    Pset_WallCommon.IsExternal says so; INTERNAL-flagged exterior walls are
    corrected to their inner face (_exterior_wall_inner_face).

    External doors are glazed doors when *doors_glazed* (the add-on's DIN 4108-2
    convention: they count fully as openings); their glazed fraction comes from
    frame data, the frame override, or 1 - *frame_default* (the room's frame share)."""
    world_xf, to_world = _space_to_world(space, placement_mod, np_mod, unit_scale)
    rels = [r for r in (getattr(space, "BoundedBy", None) or []) if r.is_a("IfcRelSpaceBoundary")]
    geom = {}
    for rel in rels:
        try:
            g = _boundary_geometry(rel, np_mod, placement_mod, unit_scale)
        except Exception:
            g = None
        if g is not None:
            geom[rel.id()] = g
    ctrs = [g[1] for g in geom.values()]
    space_ctr = np_mod.mean(np_mod.array(ctrs), axis=0) if ctrs else None

    ev = {"walls": [], "windows": [], "floors": [], "ceilings": []}
    for rel in rels:
        el = getattr(rel, "RelatedBuildingElement", None)
        g = geom.get(rel.id())
        if el is None or g is None:
            continue
        area, centroid, normal, verts = g
        out = _compute_wall_offset(normal, centroid, space_ctr, world_xf, 1.0, np_mod)
        if out is None or len(verts) < 3:
            continue
        flag = (getattr(rel, "InternalOrExternalBoundary", None) or "").upper()

        if abs(out[2]) > 0.7:                                      # floor or ceiling
            ptype = (getattr(el, "PredefinedType", None) or "").upper()
            entry = {"external": flag.startswith("EXTERNAL"), "area": area, "element": el,
                     "earth": "EARTH" in flag or ptype == "BASESLAB"}
            (ev["floors"] if out[2] < 0 else ev["ceilings"]).append(entry)
            continue

        plan_len = math.hypot(out[0], out[1])
        n2 = (out[0] / plan_len, out[1] / plan_len)
        if el.is_a("IfcWindow") or el.is_a("IfcDoor"):
            if not (flag.startswith("EXTERNAL") or _is_external_opening(el, ue) is True):
                continue                                           # interior door
            host = _opening_host_wall(el, model)
            T = (_get_wall_thickness(host, ue, unit_scale, tool.Ifc.get_object(host))
                 if host is not None else None) or 0.30
            is_door = el.is_a("IfcDoor")
            if is_door and not doors_glazed:
                kind, gf = "Door", 1.0
            else:
                kind = "GlassDoor" if is_door else "Window"
                if frame_override is not None:
                    gf = 1.0 - frame_override
                else:
                    gf, had_data = _opening_glass_fraction(el, ue, unit_scale)
                    if is_door and not had_data:
                        gf = 1.0 - frame_default
                if is_door and gf < 0.05:              # frame data leave no glass:
                    kind, gf = "Door", 1.0             # effectively an opaque door
            ev["windows"].append({"pts": [to_world(v) for v in verts], "normal": n2,
                                  "thickness": T, "element": el, "glass_fraction": gf,
                                  "kind": kind, "name": getattr(el, "Name", None) or "opening"})
            continue

        if el.is_a("IfcWall"):
            T = _get_wall_thickness(el, ue, unit_scale, tool.Ifc.get_object(el)) or 0.20
            external = _is_external_wall(el, ue)
            pts = (_exterior_wall_inner_face(verts, normal, centroid, space_ctr, world_xf,
                                             to_world, T, flag.startswith("EXTERNAL"), np_mod)
                   if external else [to_world(v) for v in verts])
            if pts:
                ev["walls"].append({"seg": _plan_extent(pts, n2), "normal": n2, "thickness": T,
                                    "z": (min(p[2] for p in pts), max(p[2] for p in pts)),
                                    "external": external, "element": el})
    return ev


def _room_surfaces(context, item):
    """EnergyPlus surfaces of the room-list *item*, simulated as its own zone.
    Returns (model dict from _room_surface_model, warnings) or (None, warnings)."""
    import bmesh as bm_mod
    scene = context.scene
    tool, ue = _get_ifc_tools()
    if tool is None or tool.Ifc.get() is None:
        return None, ["No IFC project loaded."]
    np_mod, placement_mod = _get_geom_tools()
    if np_mod is None:
        return None, ["NumPy is not available."]
    model = tool.Ifc.get()
    unit_scale = _get_unit_scale(model)
    space = model.by_guid(item.global_id)

    # The user's zoning, with this room taken out as a zone of its own, so walls
    # to neighbouring rooms follow the standard's cross-zone rules.
    groups = {k: [it for it in v if it.global_id != item.global_id]
              for k, v in _build_zone_groups(scene, model).items()}
    groups = {k: v for k, v in groups.items() if v}
    room_key = (_space_condition(item, scene), f"room:{item.global_id}", "", 0)
    groups[room_key] = [item]
    wall_to_zones = _build_zone_adjacency(model, groups)

    bm, footprint, z_lo, z_hi, has_geom = _zone_footprint(
        room_key, [item], model, tool, ue, np_mod, placement_mod, bm_mod,
        unit_scale, wall_to_zones, scene.bim_transform_standard)
    bm.free()
    if footprint is None:
        return None, ["Room has no usable boundary geometry." if not has_geom
                      else "Footprint could not be built (Shapely missing or degenerate geometry)."]

    warnings = []
    if footprint.geom_type == "MultiPolygon":
        footprint = max(footprint.geoms, key=lambda p: p.area)
        warnings.append("Room footprint has several parts; only the largest is simulated.")
    if list(footprint.interiors):
        warnings.append("Room footprint has holes; they are ignored.")

    frame = (scene.bim_project_frame_fraction / 100.0) if scene.bim_project_frame_override else None
    ev = _room_evidence(space, model, tool, ue, np_mod, placement_mod, unit_scale, frame,
                        doors_glazed=scene.bim_bem_doors_glazed,
                        frame_default=_effective_frame_fraction(item, scene))
    if scene.bim_bem_party_walls:
        warnings += _mark_party_walls(ev, space, model, tool, ue, np_mod, placement_mod, unit_scale)
    result = _room_surface_model(list(footprint.exterior.coords), z_lo, z_hi, ev)
    return result, warnings + result["warnings"]


def _wall_meshes(model, tool):
    """[(IfcWall, world vertex list)] of every wall with a Blender mesh."""
    out = []
    for el in model.by_type("IfcWall"):
        obj = tool.Ifc.get_object(el)
        if obj is None or obj.type != 'MESH':
            continue
        mw = obj.matrix_world
        out.append((el, [tuple(mw @ v.co) for v in obj.data.vertices]))
    return out


def _party_wall_cache(model, tool, ue, np_mod, placement_mod, unit_scale):
    """Wall faces of every space and the wall meshes, computed once and shared by
    all party-wall checks of one run (U-value query, simulation)."""
    faces = []
    for s2 in model.by_type("IfcSpace"):
        try:
            ev2 = _room_evidence(s2, model, tool, ue, np_mod, placement_mod, unit_scale)
        except Exception:
            continue
        for f in ev2["walls"]:                 # any wall face, whatever its IsExternal flag
            faces.append(dict(f, space=getattr(s2, "Name", None) or "space", space_id=s2.id()))
    return {"faces": faces, "meshes": None, "model": model, "tool": tool}


def _mark_party_walls(ev, space, model, tool, ue, np_mod, placement_mod, unit_scale,
                      cache=None):
    """Turn exterior wall faces of *ev* that have another space's wall directly
    behind them - or another wall lying against them - into party walls
    (adiabatic, full thickness).  Returns notes naming each party wall and its
    neighbour.  Pass a _party_wall_cache when checking many spaces."""
    if cache is None:
        cache = _party_wall_cache(model, tool, ue, np_mod, placement_mod, unit_scale)
    others = [f for f in cache["faces"] if f["space_id"] != space.id()]
    notes = []
    for f in ev["walls"]:
        if not f["external"]:
            continue
        name = getattr(f["element"], "Name", "?")
        partner = _party_wall_partner(f, others)
        if partner is not None:
            f["external"], f["party"] = False, True
            notes.append(f"Party wall {name} -> neighbouring "
                         f"{getattr(partner['element'], 'Name', '?')} (space {partner['space']}): "
                         "adiabatic")
            continue

        # No space behind it: is another wall lying flat against its outer face?
        if cache["meshes"] is None:
            cache["meshes"] = _wall_meshes(model, tool)
        touching = None
        for el2, pts in cache["meshes"]:
            if el2 == f["element"]:
                continue
            ov_u, ov_z = _face_contact(f, pts)
            if ov_u >= 0.5 and ov_z >= 0.5:
                touching = el2
                break
        if touching is not None:
            f["external"], f["party"] = False, True
            notes.append(f"Party wall {name} -> wall {getattr(touching, 'Name', '?')} lies against "
                         "it (no space modelled behind): adiabatic")
            continue
        nearest = _opposite_walls(f, others)
        if nearest:
            dist, other = nearest[0]
            notes.append(f"Exterior wall {name}: nearest wall of another space behind it is "
                         f"{getattr(other['element'], 'Name', '?')} (space {other['space']}) "
                         f"at {dist:.2f} m - more than {f['thickness']:.2f} + "
                         f"{other['thickness']:.2f} m, so kept as outdoors")
        else:
            notes.append(f"Exterior wall {name}: no space or wall found behind it - outdoors")
    return notes


def _ifc_layers(el, ue, unit_scale, surface_type):
    """(layers, reason): construction layers of an element from its IFC layer
    set, outside first; layers is None when the set is missing or incomplete,
    and *reason* then says why ("no layer set", "λ missing: Beton, ...").

    Assumed order: walls list the outside layer first; slab layers stack from
    the bottom up, so they are reversed for ceilings and roofs (outside = top)."""
    layer_set = _element_layer_set(el, ue)
    if layer_set is None:
        return None, "no layer set"
    layers, no_lambda = [], []
    for layer in (getattr(layer_set, "MaterialLayers", None) or []):
        d, mat = getattr(layer, "LayerThickness", None), getattr(layer, "Material", None)
        if d is None or mat is None:
            return None, "layer without thickness or material"
        if float(d) <= 0:
            continue
        props = _material_thermal_props(mat, ue)
        name = getattr(mat, "Name", None) or "Material"
        if props["lambda"] is None or props["lambda"] <= 0:
            no_lambda.append(name)
            continue
        layers.append({"name": name,
                       "thickness": float(d) * unit_scale, "conductivity": props["lambda"],
                       "density": props["density"], "specific_heat": props["heat_capacity"]})
    if no_lambda:
        return None, "λ missing: " + ", ".join(sorted(set(no_lambda)))
    if not layers:
        return None, "empty layer set"
    return (layers[::-1] if surface_type in ("Ceiling", "Roof") else layers), ""


def _default_layers(surface_type):
    library = _load_library("materials")
    out = []
    for name, d in _DEFAULT_CONSTRUCTIONS.get(surface_type, _DEFAULT_CONSTRUCTIONS["Wall"]):
        e = library[name]
        out.append({"name": name, "thickness": d, "conductivity": e["lambda"],
                    "density": e["density"], "specific_heat": e["heat_capacity"]})
    return out


def _u_matched_layers(u, surface_type):
    """A construction with exactly the U-value *u*: the typical massive layer of
    the surface type (thermal mass) plus insulation sized to reach *u*.  If the
    massive layer alone already insulates better than *u*, a single no-mass
    layer with the required resistance is used instead."""
    library = _load_library("materials")
    mass_name, mass_d = _DEFAULT_CONSTRUCTIONS.get(surface_type, _DEFAULT_CONSTRUCTIONS["Wall"])[-1]
    m = library[mass_name]
    mass = {"name": mass_name, "thickness": mass_d, "conductivity": m["lambda"],
            "density": m["density"], "specific_heat": m["heat_capacity"]}
    r_needed = 1.0 / u - (_UVAL_R_SI + _UVAL_R_SE)
    r_ins = r_needed - mass_d / m["lambda"]
    if r_ins <= 0.01:
        return [{"name": f"U {u:.2f}", "r_value": max(r_needed, 0.01)}]
    ins = library["Dämmstoff (allgemein)"]
    insulation = {"name": "Dämmung (U-angepasst)", "thickness": r_ins * ins["lambda"],
                  "conductivity": ins["lambda"], "density": ins["density"],
                  "specific_heat": ins["heat_capacity"]}
    # outside first: insulation outside, mass inside (ceilings/floors: mass on the room side)
    return [insulation, mass]


def _scene_default_u(scene, surface_type, boundary):
    """Default U-value of the U-Value Calculator for a surface type."""
    if surface_type == "Roof":
        return scene.bim_uval_default_roof
    if surface_type == "Floor":
        return scene.bim_uval_default_floor
    return scene.bim_uval_default_wall


def _halve_layers(layers):
    """Adiabatic partitions are shared with the neighbouring room: model half of
    each layer so the room does not get the neighbour's thermal mass too."""
    out = []
    for l in layers:
        l = dict(l)
        if l.get("r_value") is not None:
            l["r_value"] /= 2.0
        else:
            l["thickness"] /= 2.0
        out.append(l)
    return out


def _room_constructions(scene, result, ue, unit_scale, constructions=None):
    """Resolve the IFC elements of a surface model into EnergyPlus constructions.
    Sets "construction" on every surface, window and internal-mass entry; returns
    (constructions, notes).  Pass *constructions* to collect several zones in one
    dict.  Paired interzone surfaces get the full construction, side B mirrored."""
    constructions = {} if constructions is None else constructions
    notes = []
    counts = {"layers": 0, "no_mass": 0}
    fallbacks = {}          # reason -> number of surfaces

    for s in result["surfaces"]:
        el, typ = s["element"], s["type"]
        adiabatic = s["boundary"] in ("Adiabatic", "Surface")   # no outdoor default U"
        el_name = (getattr(el, "Name", None) or typ) if el is not None else typ
        if el is None:
            layers, reason = None, "no IFC element found behind the surface"
        else:
            layers, reason = _ifc_layers(el, ue, unit_scale, typ)
        if layers:
            counts["layers"] += 1
            counts["no_mass"] += sum(1 for l in layers if not (l["density"] and l["specific_heat"]))
            key = f"{el_name} #{el.id()}"
            source = "IFC layers"
        else:
            kind = _classify_element_kind(el) if el is not None else None
            u = _u_from_pset(el, ue, kind) if kind else None
            if u:
                source = "U-value from IFC"
            elif adiabatic:
                u, source = None, "typical massive construction"
            else:
                u = _scene_default_u(scene, typ, s["boundary"])
                source = "default U-value (U-Value Calculator)"
            if u:
                layers = _u_matched_layers(u, typ)
                key = f"{el_name} U{u:.2f}" + (f" #{el.id()}" if el is not None else "")
            else:
                layers = _default_layers(typ)
                key = f"Default {typ}"
            label = f"{s['boundary'].lower()} {typ.lower()}: {reason} -> {source}"
            fallbacks[label] = fallbacks.get(label, 0) + 1
        s["construction_source"] = source
        if s["boundary"] == "Surface":                # shared wall/slab: full, mirrored on side B
            if s.get("pair_side") == "B":
                layers, key = layers[::-1], key + " (rev)"
        elif adiabatic and not s.get("party"):        # party walls belong wholly to this house
            layers, key = _halve_layers(layers), key + " (half)"
        constructions[key] = {"layers": layers}
        s["construction"] = key

    # Walls and slabs inside one zone: internal mass, exposed on both faces, so
    # twice the area with half of the construction.
    for im in result.get("internal_mass", []):
        el, typ = im["element"], im["type"]
        layers = _ifc_layers(el, ue, unit_scale, typ)[0] if el is not None else None
        if not layers:
            layers, key = _default_layers(typ if typ != "Wall" else "Wall"), f"Default {typ}"
        else:
            key = f"{getattr(el, 'Name', None) or typ} #{el.id()}"
        key += " (mass)"
        constructions[key] = {"layers": _halve_layers(layers)}
        im["construction"] = key
        if not im.get("both_faces"):
            im["area"], im["both_faces"] = im["area"] * 2.0, True

    for w in result["windows"]:
        el = w["element"]
        if w["type"] == "Door":
            u = _u_from_pset(el, ue, "Door") or scene.bim_uval_default_door
            key = f"Door U{u:.2f}"
            constructions[key] = {"layers": [{"name": "Door", "r_value": max(1.0 / u - _R_SURFACES, 0.01)}]}
        else:
            kind = "Door" if w["type"] == "GlassDoor" else "Window"
            default_u = scene.bim_uval_default_door if kind == "Door" else scene.bim_uval_default_window
            u = _u_from_pset(el, ue, kind) or default_u
            g = _window_g_value(el, ue) or scene.bim_project_g_value
            key = f"Glazing U{u:.2f} g{g:.2f}"
            constructions[key] = {"glazing": {"u": u, "g": g}}
        w["construction"] = key

    for label, n in sorted(fallbacks.items()):
        notes.append(f"{n}× {label}")
    if counts["no_mass"]:
        notes.append(f"{counts['no_mass']} layer(s) lack ρ or c and are modelled without mass.")
    if counts["layers"]:
        notes.append("Layer order assumed: walls outside first, slabs bottom first.")
    return constructions, notes


def _room_profile(scene, item):
    """(profile name, profile dict with the zone's heating setpoint) for a room."""
    library = _load_library("usage_profiles")
    condition = _space_condition(item, scene)
    if condition == "unheated":
        name = _UNHEATED_PROFILE
    else:
        group = next((g for g in _active_filters(scene)
                      if g.name == _item_group_key(item, scene)), None)
        name = (_group_profile(group, library)[0] if group else None) or "Wohnen"
    profile = dict(library[name])
    profile["heating_setpoint"] = _zone_heating_setpoint(profile, condition)
    return name, profile


# ---- EnergyPlus executable --------------------------------------------------

class BIM_AddonPreferences(bpy.types.AddonPreferences):
    bl_idname = __name__

    energyplus_path: StringProperty(  # type: ignore[assignment]
        name="EnergyPlus",
        description="energyplus executable; leave empty to search C:\\EnergyPlusV* and the PATH",
        subtype='FILE_PATH',
    )

    def draw(self, context):
        self.layout.prop(self, "energyplus_path")
        exe = _find_energyplus(self.energyplus_path)
        self.layout.label(text=f"Using: {exe}" if exe else "EnergyPlus not found",
                          icon="CHECKMARK" if exe else "ERROR")


def _prefs_energyplus_path(context):
    try:
        return context.preferences.addons[__name__].preferences.energyplus_path
    except (KeyError, AttributeError):
        return ""


def _find_energyplus(configured=""):
    """Path of the energyplus executable: the configured one, else the newest
    standard installation, else the PATH.  None if not found."""
    import glob
    import os
    import re
    import shutil
    if configured:
        path = bpy.path.abspath(configured)
        return path if os.path.isfile(path) else None
    candidates = (glob.glob("C:/EnergyPlusV*/energyplus.exe")
                  + glob.glob("/Applications/EnergyPlus-*/energyplus")
                  + glob.glob("/usr/local/EnergyPlus-*/energyplus"))
    if candidates:
        def version_key(p):
            return [int(n) for n in re.findall(r"\d+", os.path.basename(os.path.dirname(p)))]
        return max(candidates, key=version_key)
    return shutil.which("energyplus")


_eplus_versions = {}


def _energyplus_version(exe):
    """"major.minor" of an EnergyPlus executable (cached), e.g. "26.2"."""
    import re
    import subprocess
    if exe not in _eplus_versions:
        try:
            out = subprocess.run([exe, "--version"], capture_output=True, text=True,
                                 timeout=30).stdout
            m = re.search(r"(\d+)\.(\d+)", out or "")
            _eplus_versions[exe] = f"{m.group(1)}.{m.group(2)}" if m else None
        except (OSError, subprocess.SubprocessError):
            _eplus_versions[exe] = None
    return _eplus_versions[exe]


# ---- Running the simulation -------------------------------------------------

_bem_run = {}   # the one running simulation: proc, scene, out_dir, start, evaluation


def _run_folder(scene, room_name):
    """Output folder next to the IFC file (falls back to the temp folder)."""
    import os
    import re
    import tempfile
    import time
    props = getattr(scene, "BIMProperties", None)
    ifc = getattr(props, "ifc_file", "") if props else ""
    base = os.path.join(os.path.dirname(bpy.path.abspath(ifc)), "BIM-to-BEM runs") if ifc \
        else os.path.join(tempfile.gettempdir(), "BIM-to-BEM runs")
    safe = re.sub(r"[^\w.-]+", "_", room_name).strip("_") or "room"
    path = os.path.join(base, f"{safe}_{time.strftime('%Y%m%d-%H%M%S')}")
    os.makedirs(path, exist_ok=True)
    return path


def _redraw_ui():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()


def _write_run_outputs(scene, sql, out_dir, ev):
    """results.json, results.csv and report.html of a finished run."""
    import json
    import os
    info = ev.get("info", {})
    if ev.get("kind") == "building":
        zones = [{"name": z["name"], "net_floor_area": z["net_floor_area"],
                  "guids": z.get("guids", [])} for z in ev["zones"]]
        title = f"BIM to BEM - {info.get('granularity', 'Building')}"
    else:
        zones = [{"name": _EP_ZONE, "net_floor_area": ev["net_floor_area"],
                  "guids": ev.get("guids", [])}]
        title = f"BIM to BEM - room {info.get('room', '')}"
    meta = {"title": title, "granularity": info.get("granularity", "Selected room"),
            "station": info.get("station", ""), "version": info.get("version", ""),
            "theta_b": ev["theta_b"], "limit": ev["limit"], "usage": list(ev["usage"])}
    data = _hourly_dataset(sql, zones, meta)
    with open(os.path.join(out_dir, "results.json"), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    with open(os.path.join(out_dir, "results.csv"), "w", encoding="utf-8") as f:
        f.write(_hourly_csv(data))
    path = os.path.join(out_dir, "report.html")
    with open(path, "w", encoding="utf-8") as f:
        f.write(_report_html(data))
    scene.bim_bem_report_path = path


def _poll_energyplus():
    """Timer: watch the EnergyPlus process, evaluate when it has finished."""
    import json
    import os
    import time
    proc = _bem_run.get("proc")
    scene = bpy.data.scenes.get(_bem_run.get("scene", ""))
    if proc is None or scene is None:
        return None
    if proc.poll() is None:
        scene.bim_bem_run_message = f"Running … {time.time() - _bem_run['start']:.0f} s"
        _redraw_ui()
        return 1.0

    out_dir = _bem_run["out_dir"]
    try:
        with open(os.path.join(out_dir, "eplusout.err"), encoding="utf-8", errors="replace") as f:
            ok, n_severe, n_warn, severe = _parse_eplus_err(f.read())
    except OSError:
        ok, n_severe, n_warn, severe = False, 0, 0, ["eplusout.err not found"]
    sql = os.path.join(out_dir, "eplusout.sql")
    ev = _bem_run["evaluation"]
    if ok and os.path.exists(sql) and ev.get("kind") == "building":
        try:
            _store_building_results(scene, sql, ev, n_warn)
            scene.bim_bem_run_status = "done"
            scene.bim_bem_run_message = f"Finished in {time.time() - _bem_run['start']:.0f} s"
        except Exception as exc:          # report, don't hide
            scene.bim_bem_run_status = "failed"
            scene.bim_bem_run_message = f"Results could not be read: {exc}"
    elif ok and os.path.exists(sql):
        try:
            res = _room_results(sql, ev["theta_b"], ev["usage"], ev["net_floor_area"])
            res.update(ev["info"], eplus_warnings=n_warn, theta_b=ev["theta_b"], limit=ev["limit"])
            scene.bim_bem_result_json = json.dumps(res)
            scene.bim_bem_run_status = "done"
            scene.bim_bem_run_message = f"Finished in {time.time() - _bem_run['start']:.0f} s"
        except Exception as exc:          # report, don't hide
            scene.bim_bem_run_status = "failed"
            scene.bim_bem_run_message = f"Results could not be read: {exc}"
    elif scene.bim_bem_run_status != "cancelled":
        scene.bim_bem_run_status = "failed"
        scene.bim_bem_run_message = (f"EnergyPlus failed ({n_severe} severe error(s)): "
                                     + " | ".join(severe[:3]))
    kind = ev.get("kind")
    if scene.bim_bem_run_status == "done":
        try:
            _write_run_outputs(scene, sql, out_dir, ev)
        except Exception as exc:          # results are stored; only the report failed
            print("BIM to BEM: report not written:", exc)
    _bem_run.clear()
    if scene.bim_bem_run_status == "done":
        _auto_visualise_from_timer(scene, "results" if kind == "building" else "surfaces")
    _redraw_ui()
    return None


class BIM_OT_run_energyplus(Operator):
    bl_idname = "bim_query.run_energyplus"
    bl_label = "Run EnergyPlus"
    bl_description = ("Simulate one year with EnergyPlus at the chosen granularity - the "
                      "selected room (DIN 4108-2), every room, the BEM zones or the whole "
                      "building (runs in the background)")
    bl_options = {"REGISTER"}

    def execute(self, context):
        import json
        import os
        import subprocess
        import time
        scene = context.scene
        if _bem_run.get("proc") is not None:
            self.report({"WARNING"}, "A simulation is already running.")
            return {"CANCELLED"}
        granularity = scene.bim_bem_granularity
        item = _active_room(scene)
        if granularity == "room" and item is None:
            self.report({"WARNING"}, "Select a room in the Space List first.")
            return {"CANCELLED"}
        climate = _scene_climate(scene)
        epw = bpy.path.abspath(scene.bim_bem_epw_path) if scene.bim_bem_epw_path else ""
        if not climate or not os.path.isfile(epw):
            self.report({"WARNING"}, "Choose an EPW weather file in Global Settings first.")
            return {"CANCELLED"}
        exe = _find_energyplus(_prefs_energyplus_path(context))
        if not exe:
            self.report({"WARNING"}, "EnergyPlus not found - install it or set its path in "
                                     "the add-on preferences.")
            return {"CANCELLED"}
        version = _energyplus_version(exe)
        if not version:
            self.report({"WARNING"}, f"Could not read the EnergyPlus version of {exe}.")
            return {"CANCELLED"}

        if granularity != "room":
            try:
                msg = _run_building(context, granularity, exe, version, climate, epw)
            except ValueError as exc:
                self.report({"WARNING"}, str(exc))
                return {"CANCELLED"}
            self.report({"INFO"}, msg)
            return {"FINISHED"}

        result, warnings = _room_surfaces(context, item)
        if result is None:
            self.report({"WARNING"}, " ".join(warnings))
            return {"CANCELLED"}
        tool, ue = _get_ifc_tools()
        model = tool.Ifc.get()
        constructions, notes = _room_constructions(scene, result, ue, _get_unit_scale(model))
        profile_name, profile = _room_profile(scene, item)

        with open(epw, encoding="utf-8", errors="replace") as f:
            header = [f.readline() for _ in range(8)]
        climate = dict(climate, ground_temperatures=_parse_epw_ground_temperatures(header))
        night_ach = _NIGHT_VENT_ACH.get(scene.bim_project_nachtlueftung, 0.0)
        room = {"surfaces": result["surfaces"], "windows": result["windows"],
                "net_floor_area": item.net_floor_area}
        true_north = _true_north_offset_deg(model)
        fc = _get_fc(scene) if scene.bim_project_sonnenschutz != 'none' else None
        settings = {"version": version, "true_north": true_north, "night_ach": night_ach,
                    "day_ventilation": scene.bim_bem_day_ventilation, "fc": fc}
        epjson = _epjson_room_model(room, constructions, profile, settings, climate)
        ua_model = _model_ua(room, constructions)
        h_t = next((r.h_t for r in scene.bim_uval_results
                    if r.global_id == item.global_id and r.has_result), None)

        nutzung = scene.bim_project_nutzung if scene.bim_project_nutzung in _DIN_DYN_LIMIT else "wohn"
        region = scene.bim_project_klimaregion if scene.bim_project_klimaregion in _DIN_DYN_THETA_B else "B"
        s_vorh, s_zul = _s_vorh(item, scene), _space_szul(item, scene)
        evaluation = {
                "kind": "room", "guids": [item.global_id],
                "theta_b": _DIN_DYN_THETA_B[region], "usage": _DIN_DYN_USAGE[nutzung],
                "limit": _DIN_DYN_LIMIT[nutzung], "net_floor_area": item.net_floor_area,
                "info": {"room": item.name, "profile": profile_name, "region": region,
                         "nutzung": nutzung, "station": climate.get("city", ""),
                         "version": version, "night_ach": night_ach,
                         "net_floor_area": item.net_floor_area,
                         "windows": len(result["windows"]),
                         "s_vorh": s_vorh, "s_zul": s_zul,
                         "ua_model": ua_model, "h_t": h_t, "true_north": true_north,
                         "fc": fc, "day_ventilation": scene.bim_bem_day_ventilation,
                         "ua_rows": sorted(_ua_breakdown(room, constructions),
                                           key=lambda r: -r["ua"]),
                         "notes": warnings + notes}}
        _start_energyplus(scene, exe, epw, epjson, item.name, evaluation)
        self.report({"INFO"}, f"EnergyPlus {version} started for {item.name}.")
        return {"FINISHED"}


class BIM_OT_cancel_energyplus(Operator):
    bl_idname = "bim_query.cancel_energyplus"
    bl_label = "Cancel"
    bl_description = "Stop the running EnergyPlus simulation"
    bl_options = {"REGISTER"}

    def execute(self, context):
        proc = _bem_run.get("proc")
        if proc is not None and proc.poll() is None:
            proc.kill()
        context.scene.bim_bem_run_status = "cancelled"
        context.scene.bim_bem_run_message = "Cancelled."
        return {"FINISHED"}


class BIM_OT_open_report(Operator):
    bl_idname = "bim_query.open_report"
    bl_label = "Open Report"
    bl_description = ("Open the results report of the last run in the web browser: monthly "
                      "energy, temperature over the year, carpet plot, comfort, energy "
                      "signature, load duration (results.csv next to it for Excel)")
    bl_options = {"REGISTER"}

    def execute(self, context):
        import os
        import webbrowser
        path = context.scene.bim_bem_report_path
        if not path or not os.path.isfile(path):
            self.report({"WARNING"}, "No report yet - run a simulation first.")
            return {"CANCELLED"}
        webbrowser.open("file:///" + path.replace("\\", "/"))
        return {"FINISHED"}


class BIM_OT_open_run_folder(Operator):
    bl_idname = "bim_query.open_run_folder"
    bl_label = "Open Run Folder"
    bl_description = "Open the folder with the EnergyPlus model, log and results"
    bl_options = {"REGISTER"}

    def execute(self, context):
        import os
        import subprocess
        import sys
        path = context.scene.bim_bem_run_dir
        if not path or not os.path.isdir(path):
            self.report({"WARNING"}, "No run folder yet.")
            return {"CANCELLED"}
        if sys.platform.startswith("win"):
            os.startfile(path)
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", path])
        return {"FINISHED"}


def _draw_run_buttons(layout, scene):
    row = layout.row(align=True)
    if scene.bim_bem_report_path:
        row.operator("bim_query.open_report", icon="GRAPH")
    row.operator("bim_query.open_run_folder", text="" if scene.bim_bem_report_path
                 else "Open Run Folder", icon="FILE_FOLDER")


def _draw_simulation_results(layout, scene):
    import json
    status = scene.bim_bem_run_status
    if status == "running":
        row = layout.row(align=True)
        row.label(text=scene.bim_bem_run_message, icon="SORTTIME")
        row.operator("bim_query.cancel_energyplus", icon="CANCEL")
        return
    if status in ("failed", "cancelled") and scene.bim_bem_run_message:
        box = layout.box()
        box.alert = status == "failed"
        _draw_wrapped(box, scene.bim_bem_run_message)
    if not scene.bim_bem_result_json:
        if scene.bim_bem_run_dir:
            _draw_run_buttons(layout, scene)
        return
    r = json.loads(scene.bim_bem_result_json)
    box = layout.box()
    passed = r["overheating_kh"] <= r["limit"]
    box.label(text=f"Results: {r['room']}  ({r['station']}, EnergyPlus {r['version']})")
    col = box.column(align=True)
    col.label(text=f"Overheating: {r['overheating_kh']:.0f} Kh/a  (limit {r['limit']:.0f})",
              icon="CHECKMARK" if passed else "CANCEL")
    col.label(text=f"θ_b,op {r['theta_b']:g} °C (region {r['region']}), "
                   f"{r['hours_above']} h above, max {r['max_operative']:.1f} °C")
    if r.get("heating_kwh_m2") is not None:
        col.label(text=f"Heating demand: {r['heating_kwh_m2']:.0f} kWh/(m²·a)  "
                       f"({r['heating_kwh']:.0f} kWh/a)")
    if r.get("s_vorh") is not None and r.get("s_zul") is not None:
        ok = r["s_vorh"] <= r["s_zul"]
        col.label(text=f"Simplified method: S_vorh {r['s_vorh']:.3f} / S_zul {r['s_zul']:.3f}",
                  icon="CHECKMARK" if ok else "CANCEL")
    if r.get("ua_model") is not None:
        h_t = r.get("h_t")
        if h_t:
            dev = (r["ua_model"] - h_t) / h_t
            col.label(text=f"Plausibility: UA model {r['ua_model']:.1f} W/K vs H_T "
                           f"{h_t:.1f} W/K ({dev:+.0%})",
                      icon="CHECKMARK" if abs(dev) <= 0.25 else "ERROR")
        else:
            col.label(text=f"UA model {r['ua_model']:.1f} W/K (run Query U-Values to compare "
                           "with H_T)", icon="INFO")
    shade = (f"F_C {r['fc']:.2f} above {_SHADING_SETPOINT:g} W/m²" if r.get("fc") is not None
             else "no sun shading")
    day = f"day {_DAY_VENT_ACH:g} 1/h" if r.get("day_ventilation") else "no day ventilation"
    col.label(text=f"Profile {r['profile']}, {shade}, {day}, night {r['night_ach']:g} 1/h")
    col.label(text=f"{r['windows']} window(s), {r['eplus_warnings']} EnergyPlus warning(s), "
                   f"true north {r.get('true_north', 0):.0f}°")
    if r.get("ua_rows"):
        ua = box.box()
        hdr = ua.row()
        hdr.alignment = "LEFT"
        hdr.prop(scene, "bim_bem_ua_expanded", text="UA Breakdown (largest first)",
                 icon='TRIA_DOWN' if scene.bim_bem_ua_expanded else 'TRIA_RIGHT', emboss=False)
        if scene.bim_bem_ua_expanded:
            col = ua.column(align=True)
            for row in r["ua_rows"]:
                line = col.row(align=True)
                split = line.split(factor=0.55, align=True)
                split.label(text=f"{row['name']}: {row['construction']}")
                split.label(text=f"U {row['u']:.2f} × {row['area']:.1f} m² = {row['ua']:.1f} W/K",
                            icon="ERROR" if row["u"] > 1.0 and "Window" not in row["name"]
                            and "Door" not in row["name"] else "NONE")
    if r.get("notes"):
        notes = box.box()
        for n in r["notes"][:6]:
            _draw_wrapped(notes, n)
    _draw_run_buttons(layout, scene)


def _active_room(scene):
    idx = scene.bim_query_space_index
    items = scene.bim_query_spaces
    return items[idx] if 0 <= idx < len(items) else None


def _remove_bem_preview():
    coll = bpy.data.collections.get(_BEM_PREVIEW_COLL)
    if coll is None:
        return
    for obj in list(coll.objects):
        mesh = obj.data
        bpy.data.objects.remove(obj, do_unlink=True)
        if mesh and mesh.users == 0:
            bpy.data.meshes.remove(mesh)
    bpy.data.collections.remove(coll)


class BIM_OT_preview_bem_surfaces(Operator):
    bl_idname = "bim_query.preview_bem_surfaces"
    bl_label = "Preview Room Surfaces"
    bl_description = ("Show the EnergyPlus surfaces of the selected room: blue = outdoors, "
                      "grey = adiabatic (neighbouring room), brown = ground, cyan = windows")
    bl_options = {"REGISTER"}

    def execute(self, context):
        scene = context.scene
        item = _active_room(scene)
        if item is None:
            self.report({"WARNING"}, "Select a room in the room list first.")
            return {"CANCELLED"}
        result, warnings = _room_surfaces(context, item)
        _remove_bem_preview()
        if result is None:
            self.report({"WARNING"}, " ".join(warnings))
            return {"CANCELLED"}

        # Same viewport handling as the other colour modes: back up colours and
        # shading once, then show the model grey and transparent around the room.
        global _bim_bem_backup, _bim_bem_shading
        if not scene.bim_query_viz_active:
            _bim_bem_backup = {o.name: tuple(o.color) for o in scene.objects if o.type == 'MESH'}
        for area in context.screen.areas:
            if area.type == 'VIEW_3D':
                shd = area.spaces[0].shading
                if not scene.bim_query_viz_active:
                    _bim_bem_shading = {'type': shd.type,
                                        'color_type': getattr(shd, 'color_type', 'MATERIAL')}
                _set_view3d_shading(shd, 'SOLID', 'OBJECT')
                break
        for obj in scene.objects:
            if obj.type == 'MESH':
                obj.color = (0.7, 0.7, 0.7, 0.1)

        coll = bpy.data.collections.new(_BEM_PREVIEW_COLL)
        scene.collection.children.link(coll)
        windows_by_wall = {}
        for w in result["windows"]:
            windows_by_wall.setdefault(w["wall"], []).append(w)

        def add(name, verts, color_key, offset=(0.0, 0.0, 0.0)):
            mesh = bpy.data.meshes.new(name)
            mesh.from_pydata([(v[0] + offset[0], v[1] + offset[1], v[2] + offset[2])
                              for v in verts], [], [list(range(len(verts)))])
            obj = bpy.data.objects.new(name, mesh)
            coll.objects.link(obj)
            rgb = _BEM_SURFACE_COLORS[color_key]
            obj.color = (rgb[0], rgb[1], rgb[2], 1.0)
            obj.data.materials.append(_make_bim_material(f"BEM_{color_key}", rgb, 1.0, True))

        for i, s in enumerate(result["surfaces"]):
            add(f"{s['type']}_{i}_{s['boundary']}", s["verts"], s["boundary"])
        for j, w in enumerate(result["windows"]):
            # lift windows 1 cm off their wall so they stay visible
            nx, ny, nz = _newell_normal(w["verts"])
            n = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
            add(f"{w['type']}_{j}", w["verts"], w["type"], (nx / n * 0.01, ny / n * 0.01, 0.0))

        scene.bim_query_colorize_mode = 'surfaces'
        scene.bim_query_viz_active = True

        # Select the preview and frame it in the 3D view.
        bpy.ops.object.select_all(action='DESELECT')
        for obj in coll.objects:
            obj.select_set(True)
        if coll.objects:
            context.view_layer.objects.active = coll.objects[0]
        for area in context.screen.areas:
            if area.type == 'VIEW_3D':
                region = next((r for r in area.regions if r.type == 'WINDOW'), None)
                if region is not None:
                    with context.temp_override(area=area, region=region):
                        bpy.ops.view3d.view_selected()
                break

        n_out = sum(1 for s in result["surfaces"] if s["boundary"] == "Outdoors")
        n_adi = sum(1 for s in result["surfaces"] if s["boundary"] == "Adiabatic")
        scene.bim_bem_preview_summary = (
            f"{len(result['surfaces'])} surfaces ({n_out} outdoors, {n_adi} adiabatic), "
            f"{len(result['windows'])} window(s)/door(s)")
        scene.bim_bem_preview_warnings = " | ".join(warnings)
        for w in warnings:
            print("BIM to BEM:", w)
        self.report({"WARNING"} if warnings else {"INFO"},
                    scene.bim_bem_preview_summary + (f". {len(warnings)} warning(s)." if warnings else "."))
        return {"FINISHED"}


class BIM_OT_clear_bem_preview(Operator):
    bl_idname = "bim_query.clear_bem_preview"
    bl_label = "Clear Preview"
    bl_description = "Remove the EnergyPlus surface preview"
    bl_options = {"REGISTER"}

    def execute(self, context):
        scene = context.scene
        _remove_bem_preview()
        if scene.bim_query_viz_active and scene.bim_query_colorize_mode == 'surfaces':
            bpy.ops.bim_query.reset_colors()
        scene.bim_bem_preview_summary = ""
        scene.bim_bem_preview_warnings = ""
        return {"FINISHED"}


# --------------------------------------------------------------------------- #
# UI: panels
# --------------------------------------------------------------------------- #
# Layout (sidebar tab "BIM to BEM"), every control exists exactly once:
#   BIM to BEM (header)    one viewport colour control for all colour modes
#   Spaces                 the room list, usage groups (include / condition /
#                          profile), details of the selected space
#   Project Settings       climate & site, use & construction, glazing &
#                          shading, default U-values, modelling rules
#   Overheating            DIN 4108-2 simplified method (S_vorh vs S_zul)
#   Heat Loss              U-values, H_T, Φ_T
#   Thermal Zoning         standard, Transform into Zones, IFC output
#   BEM Model              readiness check  > Fill In Missing Data
#                                           > EnergyPlus Simulation

def _foldout(layout, scene, prop, text, icon="NONE"):
    """Collapsible box: draws the header and returns the box when expanded,
    otherwise None."""
    box = layout.box()
    row = box.row()
    row.alignment = "LEFT"
    open_ = getattr(scene, prop)
    row.prop(scene, prop, text=text, emboss=False,
             icon='TRIA_DOWN' if open_ else 'TRIA_RIGHT')
    return box if open_ else None


def _labeled(col, scene, label, prop):
    row = col.split(factor=0.5)
    row.label(text=label)
    row.prop(scene, prop, text="")


def _ifc_ready(layout):
    tool, _ = _get_ifc_tools()
    if tool is None:
        layout.label(text="Bonsai not detected - install and enable Bonsai.", icon="ERROR")
        return False
    if tool.Ifc.get() is None:
        layout.label(text="No IFC project loaded.", icon="INFO")
        return False
    return True


def _space_label(item):
    if item.long_name and item.long_name != item.name:
        return f"{item.name} – {item.long_name}"
    return item.name or "(unnamed)"


# ---- Viewport colours: one control for every colour mode -------------------

def _zone_object_color(obj):
    """Colour of a zone boundary object: stored at creation, else read from its
    emission material."""
    rgb = obj.get("bim_bem_color")
    if rgb:
        return tuple(rgb)[:3]
    mat = obj.active_material
    if mat and mat.use_nodes:
        for node in mat.node_tree.nodes:
            if node.type == 'EMISSION':
                return tuple(node.inputs["Color"].default_value)[:3]
    return (0.5, 0.5, 0.5)


def _show_zones(context):
    """Show the zone objects of the last Transform into Zones in their colours,
    hiding the spaces they replace.  Returns (status, message)."""
    global _bim_bem_backup, _bim_bem_shading, _bim_bem_hidden
    scene = context.scene
    coll = bpy.data.collections.get(_BEM_ZONE_COLL)
    if coll is None or not coll.objects:
        return "CANCELLED", "No zones yet - run Transform into Zones (BEM Transformation)."
    tool, _ = _get_ifc_tools()
    model = tool.Ifc.get() if tool else None
    if not scene.bim_query_viz_active:
        _bim_bem_backup = {o.name: tuple(o.color) for o in scene.objects if o.type == 'MESH'}
    for area in context.screen.areas:
        if area.type == 'VIEW_3D':
            shd = area.spaces[0].shading
            if not scene.bim_query_viz_active:
                _bim_bem_shading = {'type': shd.type,
                                    'color_type': getattr(shd, 'color_type', 'MATERIAL')}
            _set_view3d_shading(shd, 'SOLID', 'OBJECT')
            break
    coll.hide_viewport = False
    zone_objs = set(coll.objects)
    for obj in zone_objs:
        rgb = _zone_object_color(obj)
        obj.color = (rgb[0], rgb[1], rgb[2], 1.0)
    if model is not None:
        for item in scene.bim_query_spaces:
            try:
                obj = tool.Ifc.get_object(model.by_guid(item.global_id))
            except Exception:
                obj = None
            if obj is not None and not obj.hide_viewport:
                obj.hide_viewport = True
                _bim_bem_hidden.add(obj.name)
    for obj in scene.objects:
        if obj.type == 'MESH' and obj not in zone_objs:
            obj.color = (0.7, 0.7, 0.7, 0.1)
    scene.bim_query_colorize_mode = 'zones'
    scene.bim_query_viz_active = True
    return "FINISHED", f"Showing {len(zone_objs)} zone(s)."


def _apply_color_mode(context, mode):
    """Colour the viewport by *mode*.  Returns (status, message)."""
    scene = context.scene
    if mode in ("ranking", "compliance"):
        status, msg = _apply_colorize(context, compliance_mode=(mode == "compliance"))
    elif mode == "heating":
        status, msg = _apply_colorize_heating(context)
    elif mode == "zones":
        status, msg = _show_zones(context)
    elif mode == "readiness":
        status, msg = _apply_colorize_readiness(context)
    elif mode == "uvalues":
        if not scene.bim_uval_results:
            status, msg = "CANCELLED", "Run Query U-Values (Extra Tools › Heat Loss) first."
        else:
            ok = bpy.ops.bim_query.colorize_u_values()
            status, msg = ("FINISHED" if "FINISHED" in ok else "CANCELLED"), ""
    elif mode == "surfaces":
        ok = bpy.ops.bim_query.preview_bem_surfaces()
        status, msg = ("FINISHED" if "FINISHED" in ok else "CANCELLED"), ""
    elif mode == "results":
        status, msg = _apply_colorize_results(context)
    elif mode == "year":
        status, msg = _apply_year_view(context)
    else:
        status, msg = "CANCELLED", f"Unknown colour mode {mode}."
    scene.bim_query_colorize_mode = mode          # some colour functions set it, too
    if status == "FINISHED":
        scene.bim_color_applied = mode
    return status, msg


_auto_suppressed = [False]   # True while an operator runs another one internally


def _auto_visualise(context, mode=None):
    """After the user has clicked Show once, the visualisation follows their
    actions: switch to *mode* (or redraw the current one when None).  Does
    nothing - and never fails an operation - while following is off.
    Returns True if the viewport was coloured."""
    scene = context.scene
    if not getattr(scene, "bim_viz_follow", False) or _auto_suppressed[0]:
        return False
    try:
        status, _msg = _apply_color_mode(context, mode or scene.bim_query_colorize_mode)
    except Exception as exc:             # visualisation must never break an operation
        print("BIM to BEM: visualisation not updated:", exc)
        return False
    return status == "FINISHED"


def _auto_visualise_from_timer(scene, mode):
    """_auto_visualise for code running outside an operator (e.g. the simulation
    timer), with a window context so the 3D view can be found."""
    wm = bpy.context.window_manager
    win = wm.windows[0] if wm and wm.windows else None
    if win is None:
        return
    with bpy.context.temp_override(window=win, screen=win.screen, scene=scene):
        _auto_visualise(bpy.context, mode)


class BIM_OT_apply_colors(Operator):
    bl_idname = "bim_query.apply_colors"
    bl_label = "Show"
    bl_description = ("Colour the viewport by the selected mode. From now on the visualisation "
                      "follows your actions until you click Reset")
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        status, msg = _apply_color_mode(context, context.scene.bim_query_colorize_mode)
        if status == "FINISHED":
            context.scene.bim_viz_follow = True
        if msg:
            self.report({"INFO"} if status == "FINISHED" else {"WARNING"}, msg)
        return {status}


def _draw_color_legend(layout, scene):
    mode = scene.bim_query_colorize_mode
    col = layout.column(align=True)
    if mode == "ranking":
        col.prop(scene, "bim_query_ranking_metric", text="Metric")
        if scene.bim_query_ranking_metric in ('wfr_orient', 'szul_orient'):
            row = col.row(align=True)
            for side in ("n", "e", "s", "w"):
                row.prop(scene, f"bim_query_weight_{side}", text=side.upper())
        col.label(text="Dark purple = most critical, yellow = least.", icon="INFO")
    elif mode == "compliance":
        col.label(text="Dark purple = fails (S_vorh > S_zul), yellow = passes.", icon="INFO")
    elif mode == "heating":
        col.label(text="Orange = heated, amber = low-heated, blue = unheated.", icon="INFO")
    elif mode == "zones":
        col.label(text="One colour per zone (warm = heated, blue = unheated).", icon="INFO")
    elif mode == "uvalues":
        row = col.row(align=True)
        row.prop(scene, "bim_uval_color_min", text="Min U")
        row.prop(scene, "bim_uval_color_max", text="Max U")
        col.label(text="Yellow = low U (good), purple = high U (poor).", icon="INFO")
    elif mode == "readiness":
        col.row().prop(scene, "bim_bem_colorize_by", expand=True)
        if scene.bim_bem_colorize_by == 'count':
            col.label(text="Green = complete, yellow → red = more missing data.", icon="INFO")
        else:
            col.label(text="Red = error, orange = warning, blue = note, green = complete.",
                      icon="INFO")
    elif mode == "surfaces":
        col.label(text="Selected room: blue = outdoors, grey = adiabatic,", icon="INFO")
        col.label(text="brown = ground, cyan = windows (glazed area).", icon="BLANK1")
        if scene.bim_bem_preview_summary:
            col.label(text=scene.bim_bem_preview_summary)
        for w in (scene.bim_bem_preview_warnings.split(" | ")[:4]
                  if scene.bim_bem_preview_warnings else []):
            _draw_wrapped(col, w)
    elif mode == "results":
        _draw_results_legend(col, scene)
    elif mode == "year":
        _draw_year_legend(col, scene)


class BIM_PT_query(Panel):
    bl_label = "BIM to BEM"
    bl_idname = "BIM_PT_query"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "BIM to BEM"

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        if not _ifc_ready(layout):
            return
        layout.operator("bim_query.enable_spatial_decomposition", icon="HIDE_OFF",
                        depress=scene.bim_spaces_available)
        row = layout.row(align=True)
        row.operator("bim_query.add_selected", icon="ADD")
        row.operator("bim_query.refresh", text="", icon="FILE_REFRESH")

        n = len(scene.bim_query_spaces)
        box = _foldout(layout, scene, "bim_space_list_expanded", f"Space List ({n})")
        if not box:
            return
        _list_state['query']['n_drawn'] = 0
        q_col = box.column(align=True)
        qhdr = _header_row(q_col, context, _list_state['query']['scrollbar'])
        qhdr.scale_y = 0.55
        qhdr.label(text="", icon="BLANK1")
        qs = qhdr.split(factor=0.40, align=True)
        qs.label(text="IFC Space Name", icon="BLANK1")
        qs2 = qs.split(factor=0.667, align=True)
        qs2.label(text="Usage")
        qvc = qs2.row()
        qvc.alignment = "CENTER"
        qvc.label(text="WFR")
        q_col.template_list("BIM_UL_query_spaces", "", scene, "bim_query_spaces",
                            scene, "bim_query_space_index", rows=8)
        row = box.row(align=True)
        row.operator("bim_query.remove", icon="REMOVE")
        row.operator("bim_query.clear", icon="TRASH")
        sub = _foldout(box, scene, "bim_spaces_groups_expanded", "Usage Groups")
        if sub:
            _draw_usage_groups(sub, scene)
        sub = _foldout(box, scene, "bim_query_detail_expanded", "Selected Space")
        if sub:
            _draw_space_detail(sub, scene)


class BIM_PT_visualisation(Panel):
    bl_label = "Visualisation"
    bl_idname = "BIM_PT_visualisation"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "BIM to BEM"
    bl_parent_id = "BIM_PT_query"
    bl_order = 0

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        row = layout.row(align=True)
        row.prop(scene, "bim_query_colorize_mode", text="")
        shown = scene.bim_query_viz_active and scene.bim_color_applied == scene.bim_query_colorize_mode
        row.operator("bim_query.apply_colors", text="" if shown else "Show",
                     icon="FILE_REFRESH" if shown else "SHADING_RENDERED")
        if scene.bim_query_viz_active:
            row.operator("bim_query.reset_colors", text="", icon="LOOP_BACK")
        if scene.bim_viz_follow:
            hint = layout.row()
            hint.scale_y = 0.8
            hint.label(text="Follows your actions - Reset to stop.", icon="LINKED")
        box = _foldout(layout, scene, "bim_color_options_expanded", "Options & Legend")
        if box:
            _draw_color_legend(box, scene)


# ---- Spaces -----------------------------------------------------------------

_COND_UI = {
    "heated":     ("Heated",     "LIGHT_SUN"),
    "low_heated": ("Low-heated", "LIGHT_HEMI"),
    "unheated":   ("Unheated",   "FREEZE"),
}


def _draw_usage_groups(box, scene):
    """One row per usage group: include in analyses, thermal condition, usage profile."""
    row = box.row(align=True)
    row.label(text="Group by:")
    row.prop(scene, "bim_query_group_by", text="")
    groups = list(_active_filters(scene))
    if not groups:
        box.label(text="Add spaces to see their usage groups.")
        return
    counts = {}
    for it in scene.bim_query_spaces:
        key = _item_group_key(it, scene)
        counts[key] = counts.get(key, 0) + 1
    library = _load_library("usage_profiles")
    hdr = box.row()
    hdr.scale_y = 0.6
    s = hdr.split(factor=0.42)
    s.label(text="Group (spaces)")
    s2 = s.split(factor=0.45)
    s2.label(text="Condition")
    s2.label(text="Usage profile")
    col = box.column(align=True)
    for g in groups:
        row = col.row(align=True)
        s = row.split(factor=0.42, align=True)
        name = g.name or ("(no long name)" if scene.bim_query_group_by == "longname" else "(untyped)")
        op = s.operator("bim_query.toggle_usage", text=f"{name} ({counts.get(g.name, 0)})",
                        icon="CHECKBOX_HLT" if g.enabled else "CHECKBOX_DEHLT",
                        depress=g.enabled, emboss=False)
        op.usage_name = g.name
        s2 = s.split(factor=0.45, align=True)
        sub = s2.row(align=True)
        sub.enabled = g.enabled
        text, icon = _COND_UI.get(g.condition, _COND_UI["heated"])
        sub.operator("bim_query.toggle_heated", text=text, icon=icon).group_name = g.name
        prof = s2.row(align=True)
        prof.enabled = g.enabled
        if g.condition == "unheated":
            prof.label(text=_UNHEATED_PROFILE)
            continue
        pname, how = _group_profile(g, library)
        text = pname if how == "chosen" else (f"{pname}?" if pname else "Choose…")
        prof.operator("bim_query.choose_usage_profile", text=text,
                      icon="NONE" if how == "chosen" else ("QUESTION" if pname else "ERROR")
                      ).group_name = g.name
    note = box.column(align=True)
    note.scale_y = 0.8
    note.label(text="Unticked groups are left out of every analysis.", icon="INFO")
    note.label(text="? = suggested from the name; click to choose.", icon="BLANK1")
    sub = _foldout(box, scene, "bim_bem_profiles_expanded", "Profile values")
    if sub:
        used = sorted({_group_profile(g, library)[0] for g in groups
                       if g.condition != "unheated"} - {None})
        for name in used:
            sub.label(text=name, icon="DOT")
            _draw_wrapped(sub, _profile_summary(library[name]))
        sub.label(text="Own profiles: usage_profiles.json in the config folder.", icon="INFO")

def _draw_space_detail(box, scene):
    idx = scene.bim_query_space_index
    items = scene.bim_query_spaces
    if not (0 <= idx < len(items)):
        box.label(text="Select a space in the list.")
        return
    item = items[idx]
    hrow = box.row(align=True)
    hrow.label(text=_space_label(item), icon="MESH_PLANE")
    if item.usage_type:
        hrow.label(text=item.usage_type)
    if not item.has_result:
        box.label(text="Not analyzed.")
        return
    sp = box.split(factor=0.5)
    sp.label(text=f"Floor:  {item.net_floor_area:.2f} m²" if item.has_floor_area else "Floor:  n/a")
    sp.label(text=f"Volume:  {item.net_volume:.2f} m³" if item.has_volume else "Volume:  n/a")
    sp = box.split(factor=0.5)
    sp.label(text=f"WFR (win+door):  {item.wfr * 100:.2f} %" if item.has_wfr else "WFR:  n/a")
    sp.label(text=f"OWR:  {item.wwr * 100:.1f} %" if item.has_wwr else "OWR:  n/a")
    wall_txt = f"{item.total_wall_area:.2f} m²" if item.total_wall_area > 0 else "n/a"
    box.label(text=f"Wall ({item.ext_wall_count} ext.):  {wall_txt}")
    box.label(text=f"Openings:  {item.total_opening_area:.2f} m²"
                   f"  (win {item.window_area:.2f} / door {item.door_area:.2f})")
    eff_ff = _effective_frame_fraction(item, scene)
    frame_src = ("override" if scene.bim_project_frame_override
                 else ("model" if item.has_frame_data else "assumed"))
    glass_wfr = item.wfr * (1.0 - eff_ff) if item.has_wfr else 0.0
    box.label(text=f"Frame share:  {eff_ff * 100:.1f}%  [{frame_src}]  →  "
                   f"effective WFR: {glass_wfr * 100:.2f}%")
    if item.openings:
        box.separator(factor=0.5)
        box.label(text="External openings:")
        wcol = box.column(align=True)
        for w in item.openings:
            wrow = wcol.row()
            wrow.label(text=w.name, icon="MESH_PLANE" if w.kind == "Door" else "MOD_LATTICE")
            area_txt = f"{w.area:.2f} m²" if w.has_area else "n/a"
            glass_txt = f"  glass: {w.glass_fraction * 100:.0f}%" if w.has_frame_data else ""
            orient = f"  {w.azimuth:.0f}° {w.cardinal}" if w.has_orientation else ""
            wrow.label(text=f"{w.kind}  {area_txt}{glass_txt}{orient}")
    active_orient = [o for o in item.orient if o.wall_area > 0 or o.opening_area > 0]
    if active_orient:
        box.separator(factor=0.5)
        box.label(text="By orientation:")
        ocol = box.column(align=True)
        for o in active_orient:
            orow = ocol.row()
            orow.label(text=o.cardinal)
            if o.has_wwr:
                orow.label(text=f"{o.wwr * 100:.0f}%  (open {o.opening_area:.2f} / wall {o.wall_area:.2f})")
            elif o.opening_area > 0:
                orow.label(text=f"open {o.opening_area:.2f}, no wall area")
            else:
                orow.label(text=f"wall {o.wall_area:.2f}")
    notes = list(item.notes.split(" | ")) if item.notes else []
    if item.wall_area_source and "element quantity" in item.wall_area_source:
        notes.insert(0, f"Wall area: {item.wall_area_source}")
    if notes:
        box.separator(factor=0.5)
        ncol = box.column(align=True)
        ncol.scale_y = 0.78
        for note in notes:
            ncol.label(text=note, icon="DOT")


# ---- Project settings ---------------------------------------------------------

class BIM_PT_project_settings(Panel):
    bl_label = "Global Settings"
    bl_idname = "BIM_PT_project_settings"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "BIM to BEM"
    bl_parent_id = "BIM_PT_query"
    bl_options = {"DEFAULT_CLOSED"}
    bl_order = 1

    def draw(self, context):
        layout = self.layout
        scene = context.scene

        box = _foldout(layout, scene, "bim_set_climate_expanded", "Climate & Site", "WORLD")
        if box:
            box.prop(scene, "bim_bem_epw_path", text="Weather (EPW)")
            climate = _scene_climate(scene)
            if scene.bim_bem_epw_path and not climate:
                box.label(text="Not a readable EPW file.", icon="ERROR")
            elif climate:
                col = box.column(align=True)
                col.scale_y = 0.85
                col.label(text=f"{climate['city']}, {climate['country']}  (WMO {climate['wmo']})")
                col.label(text=f"{climate['latitude']:.2f}°, {climate['longitude']:.2f}°   "
                               f"UTC{climate['time_zone']:+g}   {climate['elevation']:g} m")
                tool, _ = _get_ifc_tools()
                model = tool.Ifc.get() if tool else None
                site = _site_coordinates(model) if model else None
                if site:
                    d = _distance_km(site[0], site[1], climate["latitude"], climate["longitude"])
                    col.label(text=f"{d:.0f} km from the site",
                              icon="CHECKMARK" if d <= _CLIMATE_MAX_DISTANCE_KM else "ERROR")
            col = box.column(align=True)
            _labeled(col, scene, "Summer climate region (DIN 4108-2)", "bim_project_klimaregion")
            _labeled(col, scene, "Design outdoor temp. θ_e [°C]", "bim_uval_theta_e")
            col.prop(scene, "bim_uval_hdd_enabled", text="Annual estimate Q_T (heating degree days)")
            if scene.bim_uval_hdd_enabled:
                _labeled(col, scene, "HDD [Kd/a]", "bim_uval_hdd")

        box = _foldout(layout, scene, "bim_set_summer_expanded", "Use & Construction", "HOME")
        if box:
            col = box.column(align=True)
            _labeled(col, scene, "Use (DIN 4108-2)", "bim_project_nutzung")
            _labeled(col, scene, "Construction mass", "bim_project_bauart")
            _labeled(col, scene, "Night ventilation", "bim_project_nachtlueftung")
            col.prop(scene, "bim_project_passive_kuehlung", text="Passive cooling available (S₆)")

        box = _foldout(layout, scene, "bim_set_glazing_expanded", "Glazing & Shading", "MOD_LATTICE")
        if box:
            col = box.column(align=True)
            _labeled(col, scene, "g-value of glazing", "bim_project_g_value")
            _labeled(col, scene, "Sun shading (F_C)", "bim_project_sonnenschutz")
            g_le = scene.bim_project_g_value <= 0.40
            if (not g_le) and scene.bim_project_sonnenschutz in ('2_1', '2_2', '2_3'):
                _labeled(col, scene, "Glazing", "bim_project_verglasung")
            col.label(text=f"→ F_C = {_get_fc(scene):.2f}"
                           + ("   (solar control glass: S₃ +0.03)" if g_le else ""))
            col.separator(factor=0.5)
            col.prop(scene, "bim_project_frame_override", text="Override frame share")
            if scene.bim_project_frame_override:
                _labeled(col, scene, "Frame share [%]", "bim_project_frame_fraction")
            else:
                spaces = scene.bim_query_spaces
                with_data = [s for s in spaces if s.has_frame_data]
                if with_data:
                    avg = sum(s.frame_fraction for s in with_data) / len(with_data)
                    col.label(text=f"→ model average {avg * 100:.1f}% frame "
                                   f"({len(with_data)}/{len(spaces)} spaces with data)")
                else:
                    col.label(text="→ no frame data in the model (windows taken as 100% glass)")

        box = _foldout(layout, scene, "bim_uval_defaults_expanded", "Default U-Values [W/m²K]",
                       "TEMP")
        if box:
            col = box.column(align=True)
            for label, prop in (("External wall", "bim_uval_default_wall"),
                                ("Roof", "bim_uval_default_roof"),
                                ("Ground floor", "bim_uval_default_floor"),
                                ("Window", "bim_uval_default_window"),
                                ("External door", "bim_uval_default_door")):
                _labeled(col, scene, label, prop)
            col.separator(factor=0.5)
            col.prop(scene, "bim_uval_wb_enabled", text="Thermal bridge supplement Δu_WB")
            if scene.bim_uval_wb_enabled:
                _labeled(col, scene, "Δu_WB [W/m²K]", "bim_uval_delta_u_wb")
            note = box.column()
            note.scale_y = 0.8
            note.label(text="GEG reference values, used only where the IFC has no data.",
                       icon="INFO")

        box = _foldout(layout, scene, "bim_set_rules_expanded", "Modelling Rules", "MODIFIER")
        if box:
            col = box.column(align=True)
            col.prop(scene, "bim_bem_party_walls")
            col.prop(scene, "bim_bem_doors_glazed")
            col.prop(scene, "bim_bem_day_ventilation")
            note = box.column()
            note.scale_y = 0.8
            note.label(text="Used by Heat Loss and the EnergyPlus simulation.", icon="INFO")


# ---- Overheating (DIN 4108-2 simplified method) -------------------------------

class BIM_PT_extra_tools(Panel):
    bl_label = "Extra Tools"
    bl_idname = "BIM_PT_extra_tools"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "BIM to BEM"
    bl_parent_id = "BIM_PT_query"
    bl_options = {"DEFAULT_CLOSED"}
    bl_order = 4

    def draw(self, context):
        note = self.layout.column()
        note.scale_y = 0.8
        note.label(text="Summer overheating check and heat loss per space.", icon="INFO")


class BIM_PT_summer_overheating(Panel):
    bl_label = "Overheating (DIN 4108-2)"
    bl_idname = "BIM_PT_summer_overheating"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "BIM to BEM"
    bl_parent_id = "BIM_PT_extra_tools"
    bl_options = {"DEFAULT_CLOSED"}
    bl_order = 0

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        if not _ifc_ready(layout):
            return
        filters = _active_filters(scene)
        enabled = {f.name for f in filters if f.enabled}
        fail_n = pass_n = 0
        for it in scene.bim_query_spaces:
            if not it.has_result or (filters and _item_group_key(it, scene) not in enabled):
                continue
            sv, sz = _s_vorh(it, scene), _space_szul(it, scene)
            if sv is None or sz is None:
                continue
            fail_n, pass_n = (fail_n + 1, pass_n) if sv > sz else (fail_n, pass_n + 1)
        layout.label(text=f"Simplified method: {fail_n} fail / {pass_n} pass",
                     icon="ERROR" if fail_n else "CHECKMARK")

        _list_state['compliance']['n_drawn'] = 0
        c_col = layout.column(align=True)
        chdr = _header_row(c_col, context, _list_state['compliance']['scrollbar'])
        chdr.scale_y = 0.55
        chdr.label(text="", icon="BLANK1")
        cs = chdr.split(factor=0.45, align=True)
        cs.label(text="IFC Space Name", icon="BLANK1")
        cs2 = cs.split(factor=0.333, align=True)
        for text, parent in (("S_vorh", cs2),):
            c = parent.row()
            c.alignment = "CENTER"
            c.label(text=text)
        cs3 = cs2.split(factor=0.50, align=True)
        for text in ("S_zul", "Δ S"):
            c = cs3.row()
            c.alignment = "CENTER"
            c.label(text=text)
        c_col.template_list("BIM_UL_compliance", "", scene, "bim_query_spaces",
                            scene, "bim_query_space_index", rows=8)
        note = layout.column()
        note.scale_y = 0.8
        note.label(text="Inputs: Global Settings › Use & Construction, Glazing & Shading.",
                   icon="INFO")
        note.label(text="Dynamic check of a room: Simulation › Selected room.",
                   icon="BLANK1")

        box = _foldout(layout, scene, "bim_query_compliance_expanded",
                       "S_zul of the Selected Space")
        if box:
            self._draw_szul(box, scene)

    @staticmethod
    def _draw_szul(box, scene):
        idx = scene.bim_query_space_index
        items = scene.bim_query_spaces
        if not (0 <= idx < len(items)) or not items[idx].has_result:
            box.label(text="Select an analysed space.")
            return
        item = items[idx]
        box.label(text=_space_label(item), icon="MESH_PLANE")
        f_nord = _space_f_nord(item)
        s1, s2, s3, s4, s5, s6, szul = _din_szul_components(
            scene, item.wfr if item.has_wfr else 0.0, f_neig=0.0, f_nord=f_nord)
        scol = box.column(align=True)
        scol.scale_y = 0.9

        def _srow(lbl, val, note=""):
            r = scol.row()
            r.label(text=lbl)
            r.label(text=f"{val:+.3f}" + (f"  ({note})" if note else ""))
        _srow("S₁  Nachtlüftung / Bauart", s1)
        _srow("S₂  f_WG", s2, f"f_WG = {item.wfr * 100:.1f}%" if item.has_wfr else "n/a")
        _srow("S₃  Sonnenschutzglas", s3, f"g = {scene.bim_project_g_value:.2f}")
        _srow("S₄  Fensterneigung", s4, "f_neig = 0 (vertikal)")
        _srow("S₅  Orientierung", s5, f"f_nord = {f_nord:.2f}")
        _srow("S₆  Passive Kühlung", s6,
              scene.bim_project_bauart if scene.bim_project_passive_kuehlung else "nicht vorhanden")
        scol.separator(factor=0.3)
        _srow("S_zul", szul if item.has_wfr else 0.0)
        sv = _s_vorh(item, scene)
        if sv is not None:
            _srow("S_vorh", sv)


# ---- Heat loss (U-values) ------------------------------------------------------

class BIM_PT_u_value(Panel):
    bl_label = "Heat Loss (U-Values)"
    bl_idname = "BIM_PT_u_value"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "BIM to BEM"
    bl_parent_id = "BIM_PT_extra_tools"
    bl_options = {"DEFAULT_CLOSED"}
    bl_order = 1

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        if not _ifc_ready(layout):
            return
        layout.operator("bim_query.query_u_values", icon="TEMP")
        layout.template_list("BIM_UL_u_value_results", "uval", scene, "bim_query_spaces",
                             scene, "bim_query_space_index", rows=5)
        note = layout.column()
        note.scale_y = 0.8
        note.label(text="Defaults, θ_e and Δu_WB: Global Settings.", icon="INFO")
        if not scene.bim_uval_results:
            return
        box = _foldout(layout, scene, "bim_uval_detail_expanded", "Selected Space")
        if box:
            self._draw_detail(box, scene)

    @staticmethod
    def _draw_detail(box, scene):
        idx = scene.bim_query_space_index
        spaces = scene.bim_query_spaces
        if not (0 <= idx < len(spaces)):
            return
        item = spaces[idx]
        sel = next((r for r in scene.bim_uval_results
                    if r.global_id == item.global_id and r.has_result), None)
        if sel is None:
            box.label(text="Run Query U-Values for this space.")
            return
        box.label(text=_space_label(item), icon="MESH_PLANE")
        col = box.column(align=True)

        def _kind_row(label, area, ua, total, from_m):
            if total == 0:
                return
            u_avg = ua / area if area > 0 else 0.0
            r = col.split(factor=0.30)
            r.label(text=label)
            sub = r.split(factor=0.72)
            sub.label(text=f"{area:.1f} m²  U={u_avg:.2f}  → {ua:.1f} W/K")
            sub.label(text=f"{from_m}/{total} from IFC")
        _kind_row("Walls:", sel.wall_area, sel.wall_ua, sel.wall_total, sel.wall_from_model)
        _kind_row("Windows:", sel.window_area, sel.window_ua, sel.window_total,
                  sel.window_from_model)
        _kind_row("Doors:", sel.door_area, sel.door_ua, sel.door_total, sel.door_from_model)
        for label, area, ua in (("Roof:", sel.roof_area, sel.roof_ua),
                                ("Floor:", sel.floor_area, sel.floor_ua)):
            if area > 0:
                r = col.split(factor=0.30)
                r.label(text=label)
                r.label(text=f"{area:.1f} m²  U={ua / area:.2f}  → {ua:.1f} W/K")
        party = [e for e in sel.elements if e.u_source == "party wall"]
        if party:
            col.label(text=f"{len(party)} party wall(s) excluded "
                           f"({sum(e.area for e in party):.1f} m²)", icon="INFO")
        col.separator(factor=0.5)
        col.label(text=f"H_T = {sel.h_t:.1f} W/K  (Σ U·A)")
        if sel.has_phi_t:
            col.label(text=f"Φ_T = {sel.phi_t:.0f} W  (H_T · ΔT)")
            if scene.bim_uval_hdd_enabled and scene.bim_uval_hdd > 0:
                q_t = sel.phi_t * scene.bim_uval_hdd * 24.0 / 1000.0
                col.label(text=f"Q_T ≈ {q_t:.0f} kWh/a  (annual estimate)")


# ---- Thermal zoning -------------------------------------------------------------

class BIM_PT_space_transformation(Panel):
    bl_label = "BEM Transformation"
    bl_idname = "BIM_PT_space_transformation"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "BIM to BEM"
    bl_parent_id = "BIM_PT_query"
    bl_options = {"DEFAULT_CLOSED"}
    bl_order = 2

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        if not _ifc_ready(layout):
            return
        _labeled(layout.column(), scene, "Boundary rules", "bim_transform_standard")
        box = _foldout(layout, scene, "bim_zoning_options_expanded", "Zoning Options")
        if box:
            box.prop(scene, "bim_transform_group_by_usage")
            box.prop(scene, "bim_transform_cross_storey")
            note = box.column()
            note.scale_y = 0.8
            note.label(text="Conditions and profiles: Space List › Usage Groups.", icon="INFO")
        row = layout.row(align=True)
        row.operator("bim_query.transform_spaces", icon="MODIFIER")
        row.operator("bim_query.delete_zones", text="", icon="TRASH")
        layout.operator("bim_query.write_climate_profiles", icon="EXPORT")
        layout.operator("bim_query.export_zones", icon="DISK_DRIVE")

        box = _foldout(layout, scene, "bim_bem_ifc_zones_expanded", "Written to IFC")
        if box:
            tool, ue = _get_ifc_tools()
            model = tool.Ifc.get()
            site_rec = next((ue.get_pset(s, _CLIMATE_PSET) for s in model.by_type("IfcSite")
                             if ue.get_pset(s, _CLIMATE_PSET)), None)
            box.label(text=f"Site climate: {site_rec['Station']} ({site_rec['WeatherFile']})"
                      if site_rec else "Site climate: not written",
                      icon="CHECKMARK" if site_rec else "ERROR")
            zones = _bem_zones(model)
            if not zones:
                box.label(text="No zones yet - run Transform into Zones.")
                return
            col = box.column(align=True)
            for z in zones:
                rec = ue.get_pset(z, _PROFILE_PSET)
                split = col.row(align=True).split(factor=0.5, align=True)
                split.label(text=z.Name or "(zone)")
                if not rec:
                    split.label(text="no profile", icon="ERROR")
                    continue
                heat, cool = rec.get("HeatingSetpoint"), rec.get("CoolingSetpoint")
                temps = (f"{'–' if heat is None else f'{heat:g}'} / "
                         f"{'–' if cool is None else f'{cool:g}'} °C")
                split.label(text=f"{rec.get('ProfileName')}  {temps}",
                            icon="CHECKMARK" if rec.get("Assignment") == "chosen" else "QUESTION")


# ---- BEM model: readiness check (children: fill in, simulation) ---------------

class BIM_PT_bem_readiness(Panel):
    bl_label = "BEM Readiness Check"
    bl_idname = "BIM_PT_bem_readiness"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "BIM to BEM"
    bl_parent_id = "BIM_PT_space_transformation"
    bl_options = {"DEFAULT_CLOSED"}
    bl_order = 0

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        if not _ifc_ready(layout):
            return
        findings = scene.bim_bem_findings
        row = layout.row(align=True)
        row.operator("bim_query.check_bem_readiness", text="Check", icon="CHECKMARK")
        if scene.bim_bem_checked:
            n = {sev: sum(1 for f in findings if f.severity == sev) for sev in _SEVERITIES}
            row.label(text=str(n["error"]), icon="CANCEL")
            row.label(text=str(n["warning"]), icon="ERROR")
            row.label(text=str(n["info"]), icon="INFO")
            verdict = layout.row()
            verdict.scale_y = 0.8
            verdict.label(text="Not ready: resolve the errors first." if n["error"] else
                          "Ready - defaults fill the gaps." if n["warning"] else
                          "Ready for simulation.")

        box = _foldout(layout, scene, "bim_bem_requirements_expanded", "Requirements Tested")
        if box:
            per_req = {}
            for f in findings:
                per_req[f.req_id] = per_req.get(f.req_id, 0) + 1
            grid = box.grid_flow(row_major=True, columns=2, even_columns=True, align=True)
            for req in _requirements_for("energyplus"):
                cell = grid.row(align=True)
                cell.scale_y = 0.85
                if not scene.bim_bem_checked:
                    icon = "DOT"
                elif per_req.get(req["id"]):
                    icon = _SEVERITY_ICONS[req["severity"]]
                else:
                    icon = "CHECKMARK"
                count = per_req.get(req["id"])
                cell.label(text=_REQ_SHORT.get(req["id"], req["id"]) + (f" ({count})" if count else ""),
                           icon=icon)

        if scene.bim_bem_checked and findings:
            box = _foldout(layout, scene, "bim_bem_findings_expanded", f"Findings ({len(findings)})")
            if box:
                box.template_list("BIM_UL_bem_findings", "", scene, "bim_bem_findings",
                                  scene, "bim_bem_finding_index", rows=4)
                idx = scene.bim_bem_finding_index
                if 0 <= idx < len(findings):
                    f = findings[idx]
                    det = box.column(align=True)
                    det.scale_y = 0.85
                    det.label(text=f"{_REQ_SHORT.get(f.req_id, f.area)}: {f.subject}",
                              icon=_SEVERITY_ICONS.get(f.severity, "DOT"))
                    _draw_wrapped(det, f.message)
                    if f.fix:
                        _draw_wrapped(det, "Fix: " + f.fix)


class BIM_PT_bem_simulation(Panel):
    bl_label = "Simulation"
    bl_idname = "BIM_PT_bem_simulation"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "BIM to BEM"
    bl_parent_id = "BIM_PT_query"
    bl_options = {"DEFAULT_CLOSED"}
    bl_order = 3

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        item = _active_room(scene)
        granularity = scene.bim_bem_granularity
        layout.prop(scene, "bim_bem_granularity", text="Simulate")
        box = layout.box()
        if granularity == "room":
            box.label(text="Room (DIN 4108-2, single room):", icon="HOME")
            box.label(text=_space_label(item) if item else "Select a room in the Space List.")
        else:
            n = len(_sim_items(scene))
            box.label(text=f"{n} space(s) of the ticked usage groups", icon="HOME")
            if granularity == "zones":
                box.label(text="Zones as in BEM Transformation (split per storey).")
            box.prop(scene, "bim_bem_cooling")

        sub = _foldout(layout, scene, "bim_bem_sim_settings_expanded", "Boundary Conditions")
        if sub:
            region, nutzung = scene.bim_project_klimaregion, scene.bim_project_nutzung
            col = sub.column(align=True)
            col.scale_y = 0.85
            col.label(text=f"Boundary rules: {scene.bim_transform_standard.replace('_', ' ').upper()}")
            col.label(text=f"Region {region}: θ_b,op {_DIN_DYN_THETA_B.get(region, 26.0):g} °C, "
                           f"limit {_DIN_DYN_LIMIT.get(nutzung, 1200):.0f} Kh/a "
                           f"({'residential' if nutzung == 'wohn' else 'non-residential'})")
            col.label(text=f"Night ventilation {_NIGHT_VENT_ACH.get(scene.bim_project_nachtlueftung, 0):g} 1/h, "
                           f"day ventilation {'on' if scene.bim_bem_day_ventilation else 'off'}")
            col.label(text=(f"Sun shading F_C {_get_fc(scene):.2f} above {_SHADING_SETPOINT:g} W/m²"
                            if scene.bim_project_sonnenschutz != 'none' else "No sun shading"))
            climate = _scene_climate(scene)
            col.label(text=f"Weather: {climate['city'] if climate else 'none chosen'}")
            col.label(text="Change them in Global Settings.", icon="INFO")

        exe = _find_energyplus(_prefs_energyplus_path(context))
        if not exe:
            warn = layout.box()
            warn.alert = True
            warn.label(text="EnergyPlus not found.", icon="ERROR")
            _draw_wrapped(warn, "Install it from energyplus.net, or set the path in "
                                "Edit > Preferences > Add-ons > BIM to BEM.")
        row = layout.row()
        row.enabled = (bool(exe) and scene.bim_bem_run_status != "running"
                       and (item is not None or granularity != "room"))
        row.operator("bim_query.run_energyplus", icon="PLAY")
        if granularity == "room":
            _draw_simulation_results(layout, scene)
        else:
            if scene.bim_bem_run_status in ("running", "failed", "cancelled"):
                _draw_simulation_results(layout, scene)
            _draw_building_results(layout, scene)




# --------------------------------------------------------------------------- #
# EnergyPlus building model: rooms, BEM zones or the whole building (4b)
# --------------------------------------------------------------------------- #
# Every EnergyPlus zone is built from "units": the spaces of that zone on one
# storey, reduced to a footprint prism by _zone_footprint (the same function as
# the Blender zone objects).  Walls and slabs between units are paired in
# _building_surface_model; the rest follows the single-room rules.

_GRANULARITIES = (
    ('room',     "Selected room",  "One room per DIN 4108-2 (neighbouring rooms adiabatic)"),
    ('spaces',   "Every room",     "Each space is its own EnergyPlus zone"),
    ('zones',    "BEM zones",      "The zones of Transform into Zones (DIN V 18599-1 etc.)"),
    ('building', "Whole building", "All spaces in one EnergyPlus zone"),
)

_RESULT_KPIS = (
    ('heating_kwh_m2', "Heating demand",  "kWh/(m²·a)"),
    ('cooling_kwh_m2', "Cooling demand",  "kWh/(m²·a)"),
    ('overheating_kh', "Overheating",     "Kh/a above θ_b,op"),
    ('max_operative',  "Max. temperature", "°C operative"),
)


def _ep_name(text, used):
    """EnergyPlus-safe, unique object name (ASCII, no commas, max 90 chars)."""
    import re
    t = (text or "Zone")
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("Ä", "Ae"), ("Ö", "Oe"),
                 ("Ü", "Ue"), ("ß", "ss")):
        t = t.replace(a, b)
    t = re.sub(r"[^A-Za-z0-9 ._()\-]+", "_", t).strip(" _") or "Zone"
    t = t[:90]
    name, i = t, 2
    while name.upper() in used:
        name = f"{t} {i}"
        i += 1
    used.add(name.upper())
    return name


def _bem_zone_name(key):
    """IfcZone name of a zone key, as written by Transform into Zones."""
    condition, usage_key, storey_key, comp_idx = key
    return (f"{_cond_label(condition)}"
            + (f" {usage_key}" if usage_key else "")
            + (f" {storey_key}" if storey_key else "")
            + (f" ({comp_idx + 1})" if comp_idx > 0 else ""))


def _sim_items(scene):
    """Room-list spaces that take part in analyses (analysed, group ticked)."""
    filters = _active_filters(scene)
    enabled = {f.name for f in filters if f.enabled}
    return [it for it in scene.bim_query_spaces
            if it.has_result and (not filters or _item_group_key(it, scene) in enabled)]


def _simulation_zones(scene, model, granularity):
    """[(display name, ifc zone name or None, [items])] for the granularity."""
    items = _sim_items(scene)
    if granularity == "spaces":
        return [(_space_label(it), None, [it]) for it in items]
    if granularity == "building":
        return [("Building", None, items)] if items else []
    groups = _build_zone_groups(scene, model)
    return [(_bem_zone_name(k), _bem_zone_name(k), v) for k, v in groups.items() if v]


def _profile_from_ifc(rec):
    """Usage profile dict from a BIMtoBEM_UsageProfile record of an IfcZone."""
    return {"heating_setpoint": rec.get("HeatingSetpoint"),
            "cooling_setpoint": rec.get("CoolingSetpoint"),
            "occupancy_start": rec.get("OccupancyStart") or 0.0,
            "occupancy_end": rec.get("OccupancyEnd") or 0.0,
            "occupancy_days": rec.get("OccupancyDays") or "all",
            "people_gain": rec.get("PeopleGain") or 0.0,
            "equipment_gain": rec.get("EquipmentGain") or 0.0,
            "lighting_gain": rec.get("LightingGain") or 0.0,
            "air_change_rate": rec.get("AirChangeRate") or 0.0}


def _zone_profile(scene, items, ifc_rec=None):
    """(profile name, profile with heating setpoint, internal gains [W]) of a zone.
    An IfcZone usage record (written by Climate & Usage) wins; otherwise the
    profile of the usage group with the largest floor area.  Gains add up space
    by space with each space's own profile."""
    library = _load_library("usage_profiles")
    groups = {g.name: g for g in _active_filters(scene)}

    def item_profile(it):
        if _space_condition(it, scene) == "unheated":
            return _UNHEATED_PROFILE
        g = groups.get(_item_group_key(it, scene))
        return (_group_profile(g, library)[0] if g else None) or "Wohnen"

    def area(it):
        return it.net_floor_area if it.net_floor_area > 0 else 1.0

    condition = _dominant((_space_condition(it, scene), area(it)) for it in items) or "heated"
    gains = 0.0
    for it in items:
        p = library[item_profile(it)]
        gains += sum((p.get(k) or 0.0) for k in
                     ("people_gain", "equipment_gain", "lighting_gain")) * area(it)
    if ifc_rec:
        name, profile = ifc_rec.get("ProfileName") or "IFC", _profile_from_ifc(ifc_rec)
        return name, profile, gains
    name = _dominant((item_profile(it), area(it)) for it in items)
    profile = dict(library[name])
    profile["heating_setpoint"] = _zone_heating_setpoint(profile, condition)
    return name, profile, gains


def _polygons_without_holes(geom, min_area=0.05):
    """Shapely (Multi)Polygon -> list of rings without holes (EnergyPlus surfaces
    cannot have holes): polygons with holes are cut through each hole."""
    from shapely.geometry import LineString
    from shapely.ops import split
    todo = list(getattr(geom, "geoms", [geom]))
    out = []
    while todo:
        poly = todo.pop()
        if poly.geom_type != "Polygon" or poly.area < min_area:
            continue
        if 2.0 * poly.area / poly.length < 0.05:   # mean width < 5 cm: a sliver
            continue
        if not poly.interiors:
            out.append(list(poly.exterior.coords)[:-1])
            continue
        cx = poly.interiors[0].centroid.x
        miny, maxy = poly.bounds[1] - 1, poly.bounds[3] + 1
        parts = split(poly, LineString([(cx, miny), (cx, maxy)]))
        todo.extend(p for p in parts.geoms if p.geom_type == "Polygon")
    return out


def _horizontal_pieces(units, max_gap=0.8, min_area=0.5):
    """Floor / ceiling pieces of every unit: the overlap with the unit directly
    above / below becomes a pair, the rest keeps its own boundary."""
    from shapely.geometry import Polygon
    from shapely.ops import unary_union
    polys = [Polygon(u["ring"]).buffer(0) for u in units]
    used_ceiling = [[] for _ in units]
    used_floor = [[] for _ in units]
    for u in units:
        u["floor_pieces"], u["ceiling_pieces"] = [], []
    k = 0
    for i, lower in enumerate(units):
        for j, upper in enumerate(units):
            if i == j or not (0.0 <= upper["z_lo"] - lower["z_hi"] <= max_gap):
                continue
            inter = polys[i].intersection(polys[j])
            if inter.is_empty or inter.area < min_area:
                continue
            for ring in _polygons_without_holes(inter):
                lower["ceiling_pieces"].append({"ring": ring, "pair": (k, "A", upper["zone"])})
                upper["floor_pieces"].append({"ring": ring, "pair": (k, "B", lower["zone"])})
                k += 1
            used_ceiling[i].append(inter)
            used_floor[j].append(inter)
    for i, u in enumerate(units):
        for key, used in (("ceiling_pieces", used_ceiling[i]), ("floor_pieces", used_floor[i])):
            rest = polys[i].difference(unary_union(used)) if used else polys[i]
            for ring in _polygons_without_holes(rest):
                u[key].append({"ring": ring})


def _build_simulation_model(context, granularity):
    """Everything a building run needs: (epjson inputs, zone meta, notes) or raises
    ValueError with a message for the user."""
    import bmesh as bm_mod
    scene = context.scene
    tool, ue = _get_ifc_tools()
    model = tool.Ifc.get()
    np_mod, placement_mod = _get_geom_tools()
    if np_mod is None:
        raise ValueError("NumPy is not available.")
    unit_scale = _get_unit_scale(model)
    zone_list = _simulation_zones(scene, model, granularity)
    if not zone_list:
        raise ValueError("No spaces to simulate - add spaces and tick their usage groups.")

    # -- one unit per zone and storey -------------------------------------------------
    used_names = set()
    units_in = []                     # (zone name, ifc zone name, storey, items)
    zones_meta = []
    for label, ifc_name, items in zone_list:
        zname = _ep_name(label, used_names)
        by_storey = {}
        for it in items:
            try:
                storey = _get_storey(model.by_guid(it.global_id))
            except Exception:
                storey = ""
            by_storey.setdefault(storey, []).append(it)
        for storey, its in by_storey.items():
            units_in.append((zname, storey, its))
        zones_meta.append({"name": zname, "ifc_name": ifc_name, "items": items,
                           "net_floor_area": sum(it.net_floor_area for it in items),
                           "guids": [it.global_id for it in items]})

    keys = {}
    for n, (zname, storey, its) in enumerate(units_in):
        cond = _dominant((_space_condition(it, scene), it.net_floor_area or 1.0) for it in its)
        keys[n] = (cond or "heated", f"{zname}|{storey}|{n}", storey, 0)
    wall_to_zones = _build_zone_adjacency(model, {keys[n]: u[2] for n, u in enumerate(units_in)})

    notes = []
    frame = (scene.bim_project_frame_fraction / 100.0) if scene.bim_project_frame_override else None
    cache = (_party_wall_cache(model, tool, ue, np_mod, placement_mod, unit_scale)
             if scene.bim_bem_party_walls else None)
    units = []
    for n, (zname, storey, its) in enumerate(units_in):
        bm, footprint, z_lo, z_hi, has_geom = _zone_footprint(
            keys[n], its, model, tool, ue, np_mod, placement_mod, bm_mod,
            unit_scale, wall_to_zones, scene.bim_transform_standard)
        bm.free()
        if footprint is None:
            notes.append(f"{zname} ({storey or 'no storey'}): no usable geometry - skipped.")
            continue
        ev = {"walls": [], "windows": [], "floors": [], "ceilings": []}
        for it in its:
            space = model.by_guid(it.global_id)
            e = _room_evidence(space, model, tool, ue, np_mod, placement_mod, unit_scale, frame,
                               doors_glazed=scene.bim_bem_doors_glazed,
                               frame_default=_effective_frame_fraction(it, scene))
            if cache is not None:
                _mark_party_walls(e, space, model, tool, ue, np_mod, placement_mod,
                                  unit_scale, cache=cache)
            for k in ev:
                ev[k].extend(e[k])
        parts = list(getattr(footprint, "geoms", [footprint]))
        for part in parts:
            if part.area < 0.5:
                continue
            if list(part.interiors):
                notes.append(f"{zname}: footprint hole ignored for the walls.")
            units.append({"id": len(units), "zone": zname, "ring": list(part.exterior.coords),
                          "z_lo": z_lo, "z_hi": z_hi, "evidence": ev})
    if not units:
        raise ValueError("No zone has usable geometry.")

    _horizontal_pieces(units)
    geo = _building_surface_model(units)
    notes += geo["warnings"]

    constructions, zones = {}, []
    con_notes = []
    for meta in zones_meta:
        z = geo["zones"].get(meta["name"])
        if z is None:
            continue
        _cons, n = _room_constructions(scene, z, ue, unit_scale, constructions)
        con_notes += n
        rec = None
        if meta["ifc_name"]:
            zone_ent = next((zz for zz in _bem_zones(model) if zz.Name == meta["ifc_name"]), None)
            rec = ue.get_pset(zone_ent, _PROFILE_PSET) if zone_ent is not None else None
        pname, profile, gains = _zone_profile(scene, meta["items"], rec)
        meta["profile"] = pname
        zones.append({"name": meta["name"], "surfaces": z["surfaces"], "windows": z["windows"],
                      "internal_mass": z["internal_mass"], "profile": profile,
                      "net_floor_area": meta["net_floor_area"], "gains_w": gains})
    # collapse identical construction notes
    seen = []
    for n in con_notes:
        if n not in seen:
            seen.append(n)
    return zones, constructions, [m for m in zones_meta if m["name"] in
                                  {z["name"] for z in zones}], notes + seen


def _run_building(context, granularity, exe, version, climate, epw):
    """Prepare and start a building run.  Returns a message, or raises ValueError."""
    import os
    scene = context.scene
    tool, _ue = _get_ifc_tools()
    model = tool.Ifc.get()
    zones, constructions, meta, notes = _build_simulation_model(context, granularity)
    with open(epw, encoding="utf-8", errors="replace") as f:
        header = [f.readline() for _ in range(8)]
    climate = dict(climate, ground_temperatures=_parse_epw_ground_temperatures(header))
    fc = _get_fc(scene) if scene.bim_project_sonnenschutz != 'none' else None
    settings = {"version": version, "true_north": _true_north_offset_deg(model),
                "night_ach": _NIGHT_VENT_ACH.get(scene.bim_project_nachtlueftung, 0.0),
                "day_ventilation": scene.bim_bem_day_ventilation, "fc": fc,
                "cooling": scene.bim_bem_cooling}
    epjson = _epjson_model(zones, constructions, settings, climate)
    nutzung = scene.bim_project_nutzung if scene.bim_project_nutzung in _DIN_DYN_LIMIT else "wohn"
    region = scene.bim_project_klimaregion if scene.bim_project_klimaregion in _DIN_DYN_THETA_B else "B"
    label = dict((k, n) for k, n, _d in _GRANULARITIES)[granularity]
    evaluation = {"kind": "building", "theta_b": _DIN_DYN_THETA_B[region],
                  "usage": _DIN_DYN_USAGE[nutzung], "limit": _DIN_DYN_LIMIT[nutzung],
                  "zones": [{"name": m["name"], "net_floor_area": m["net_floor_area"],
                             "guids": m["guids"], "profile": m["profile"]} for m in meta],
                  "info": {"granularity": label, "station": climate.get("city", ""),
                           "version": version, "cooling": scene.bim_bem_cooling,
                           "fc": fc, "notes": notes, "theta_b": _DIN_DYN_THETA_B[region],
                           "limit": _DIN_DYN_LIMIT[nutzung], "region": region}}
    _start_energyplus(scene, exe, epw, epjson, f"{label} {len(zones)} zones", evaluation)
    return f"EnergyPlus {version} started: {len(zones)} zone(s) ({label})."


def _start_energyplus(scene, exe, epw, epjson, run_name, evaluation):
    """Write the model, start EnergyPlus in the background and watch it."""
    import json
    import os
    import subprocess
    import time
    out_dir = _run_folder(scene, run_name)
    model_path = os.path.join(out_dir, "model.epJSON")
    with open(model_path, "w", encoding="utf-8") as f:
        json.dump(epjson, f, indent=1, ensure_ascii=False)
    log = open(os.path.join(out_dir, "energyplus.log"), "w", encoding="utf-8")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen([exe, "-w", epw, "-d", out_dir, model_path],
                            stdout=log, stderr=subprocess.STDOUT, creationflags=flags)
    log.close()
    _bem_run.update({"proc": proc, "scene": scene.name, "out_dir": out_dir,
                     "start": time.time(), "evaluation": evaluation})
    scene.bim_bem_run_status = "running"
    scene.bim_bem_run_dir = out_dir
    scene.bim_bem_run_message = "Starting EnergyPlus …"
    if evaluation.get("kind") == "building":
        scene.bim_bem_building_json = ""
        scene.bim_bem_zone_results.clear()
    else:
        scene.bim_bem_result_json = ""
    bpy.app.timers.register(_poll_energyplus, first_interval=1.0)


def _store_building_results(scene, sql, evaluation, n_warn):
    import json
    rows, totals = _building_results(sql, evaluation["zones"], evaluation["theta_b"],
                                     evaluation["usage"])
    scene.bim_bem_zone_results.clear()
    meta = {z["name"]: z for z in evaluation["zones"]}
    for r in rows:
        it = scene.bim_bem_zone_results.add()
        it.name = r["name"]
        for key in ("net_floor_area", "heating_kwh", "cooling_kwh", "heating_kwh_m2",
                    "cooling_kwh_m2", "overheating_kh", "max_operative"):
            setattr(it, key, r[key])
        it.hours_above = r["hours_above"]
        it.guids = ",".join(meta[r["name"]]["guids"])
        it.profile = meta[r["name"]]["profile"]
    info = dict(evaluation["info"], eplus_warnings=n_warn, **totals,
                zones_over_limit=sum(1 for r in rows if r["overheating_kh"] > evaluation["limit"]))
    scene.bim_bem_building_json = json.dumps(info)
    scene.bim_bem_zone_result_index = 0


class BIMBemZoneResult(PropertyGroup):
    """Result of one EnergyPlus zone of a building simulation."""
    name: StringProperty()             # type: ignore[assignment]
    profile: StringProperty()          # type: ignore[assignment]
    guids: StringProperty()            # type: ignore[assignment]  # spaces of the zone
    net_floor_area: FloatProperty()    # type: ignore[assignment]
    heating_kwh: FloatProperty()       # type: ignore[assignment]
    cooling_kwh: FloatProperty()       # type: ignore[assignment]
    heating_kwh_m2: FloatProperty()    # type: ignore[assignment]
    cooling_kwh_m2: FloatProperty()    # type: ignore[assignment]
    overheating_kh: FloatProperty()    # type: ignore[assignment]
    max_operative: FloatProperty()     # type: ignore[assignment]
    hours_above: IntProperty()         # type: ignore[assignment]


def _kpi_value(row, kpi):
    return getattr(row, kpi)


def _kpi_unit(kpi):
    return next(u for k, _n, u in _RESULT_KPIS if k == kpi)


class BIM_UL_zone_results(UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        scene = context.scene
        kpi = scene.bim_bem_result_kpi
        row = layout.row(align=True)
        op = row.operator("bim_query.select_elements", text="", icon="RESTRICT_SELECT_OFF",
                          emboss=False)
        op.guids = item.guids
        split = row.split(factor=0.62, align=True)
        split.label(text=item.name)
        value = _kpi_value(item, kpi)
        over = kpi == "overheating_kh" and value > _building_limit(scene)
        split.label(text=f"{value:.0f}" if kpi != "max_operative" else f"{value:.1f}",
                    icon="ERROR" if over else "NONE")

    def filter_items(self, context, data, propname):
        items = getattr(data, propname)
        kpi = context.scene.bim_bem_result_kpi
        order = sorted(range(len(items)), key=lambda i: -_kpi_value(items[i], kpi))
        neworder = [0] * len(items)
        for pos, i in enumerate(order):
            neworder[i] = pos
        return [self.bitflag_filter_item] * len(items), neworder


def _building_limit(scene):
    import json
    try:
        return json.loads(scene.bim_bem_building_json).get("limit", 1200.0)
    except ValueError:
        return 1200.0


def _draw_building_results(layout, scene):
    import json
    if not scene.bim_bem_building_json:
        return
    r = json.loads(scene.bim_bem_building_json)
    box = layout.box()
    box.label(text=f"{r['granularity']}: {r['zones']} zone(s), {r['net_floor_area']:.0f} m²  "
                   f"({r['station']}, EnergyPlus {r['version']})")
    col = box.column(align=True)
    col.label(text=f"Heating demand: {r['heating_kwh_m2']:.0f} kWh/(m²·a)  "
                   f"({r['heating_kwh']:.0f} kWh/a)", icon="LIGHT_SUN")
    if r.get("cooling"):
        col.label(text=f"Cooling demand: {r['cooling_kwh_m2']:.0f} kWh/(m²·a)  "
                       f"({r['cooling_kwh']:.0f} kWh/a)", icon="FREEZE")
    col.label(text=f"Overheating: worst zone {r['max_overheating_kh']:.0f} Kh/a, "
                   f"{r['zones_over_limit']} zone(s) above {r['limit']:.0f}",
              icon="CANCEL" if r["zones_over_limit"] else "CHECKMARK")
    col.label(text=f"Max. operative temperature {r['max_operative']:.1f} °C, "
                   f"{r['eplus_warnings']} EnergyPlus warning(s)")
    layout.row().prop(scene, "bim_bem_result_kpi", text="Sort / colour by")
    layout.template_list("BIM_UL_zone_results", "", scene, "bim_bem_zone_results",
                         scene, "bim_bem_zone_result_index", rows=6)
    note = layout.column()
    note.scale_y = 0.8
    note.label(text="Viewport: Visualisation › Simulation results.", icon="INFO")
    if r.get("notes"):
        sub = _foldout(layout, scene, "bim_bem_notes_expanded", f"Notes ({len(r['notes'])})")
        if sub:
            for n in r["notes"][:12]:
                _draw_wrapped(sub, n)
    _draw_run_buttons(layout, scene)


def _apply_colorize_results(context):
    """Colour the spaces of every simulated zone by the selected result."""
    global _bim_bem_backup, _bim_bem_shading, _bim_bem_hidden
    scene = context.scene
    rows = list(scene.bim_bem_zone_results)
    if not rows:
        return "CANCELLED", "Run a building simulation first (Simulation panel)."
    tool, _ = _get_ifc_tools()
    model = tool.Ifc.get()
    kpi = scene.bim_bem_result_kpi
    values = [_kpi_value(r, kpi) for r in rows]
    lo, hi = min(values), max(values)
    for obj in scene.objects:
        if obj.name in _bim_bem_hidden:
            obj.hide_viewport = False
    _bim_bem_hidden = set()
    if not scene.bim_query_viz_active:
        _bim_bem_backup = {o.name: tuple(o.color) for o in scene.objects if o.type == 'MESH'}
    for area in context.screen.areas:
        if area.type == 'VIEW_3D':
            shd = area.spaces[0].shading
            if not scene.bim_query_viz_active:
                _bim_bem_shading = {'type': shd.type,
                                    'color_type': getattr(shd, 'color_type', 'MATERIAL')}
            _set_view3d_shading(shd, 'SOLID', 'OBJECT')
            break
    colored = set()
    for r, v in zip(rows, values):
        t = (v - lo) / (hi - lo) if hi > lo else 0.0
        rgb = _viridis_color(1.0 - t)                 # high = dark purple
        for gid in filter(None, r.guids.split(",")):
            try:
                obj = tool.Ifc.get_object(model.by_guid(gid))
            except Exception:
                obj = None
            if obj is not None and obj.type == 'MESH':
                obj.color = (rgb[0], rgb[1], rgb[2], 1.0)
                obj.hide_viewport = False
                colored.add(obj)
    for obj in scene.objects:
        if obj.type == 'MESH' and obj not in colored:
            obj.color = (0.7, 0.7, 0.7, 0.1)
    scene.bim_query_colorize_mode = 'results'
    scene.bim_query_viz_active = True
    return "FINISHED", f"Coloured {len(rows)} zone(s) by {kpi.replace('_', ' ')}."


def _draw_results_legend(col, scene):
    rows = list(scene.bim_bem_zone_results)
    col.prop(scene, "bim_bem_result_kpi", text="Result")
    if not rows:
        col.label(text="Run a building simulation first.", icon="INFO")
        return
    kpi = scene.bim_bem_result_kpi
    values = [_kpi_value(r, kpi) for r in rows]
    col.label(text=f"Yellow {min(values):.0f} → purple {max(values):.0f} {_kpi_unit(kpi)}",
              icon="INFO")


def _on_result_kpi_change(self, context):
    scene = context.scene
    if scene.bim_query_viz_active and scene.bim_query_colorize_mode == 'results':
        _apply_colorize_results(context)


# --------------------------------------------------------------------------- #
# Year view: the timeline is the hours of the year (milestone 4c)
# --------------------------------------------------------------------------- #

_persistent = getattr(getattr(bpy.app, "handlers", None), "persistent", lambda f: f)
_year_view = {}     # path, data, objects per zone - loaded from results.json


def _load_year_view(scene):
    """Hourly results of the last run (results.json) and the space objects of
    each zone.  Returns the cached view or None."""
    import json
    import os
    path = os.path.join(scene.bim_bem_run_dir, "results.json") if scene.bim_bem_run_dir else ""
    if not path or not os.path.isfile(path):
        return None
    if _year_view.get("path") != path:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        _year_view.clear()
        _year_view.update({"path": path, "data": data})
    tool, _ = _get_ifc_tools()
    model = tool.Ifc.get() if tool else None
    objs = []
    for z in _year_view["data"]["zones"]:
        zone_objs = []
        for gid in z.get("guids", []):
            try:
                obj = tool.Ifc.get_object(model.by_guid(gid)) if model else None
            except Exception:
                obj = None
            if obj is not None and obj.type == 'MESH':
                zone_objs.append(obj.name)
        objs.append(zone_objs)
    _year_view["objects"] = objs
    return _year_view


def _year_view_hour(scene):
    data = _year_view.get("data")
    n = len(data["out"]) if data else 0
    return max(0, min(n - 1, scene.frame_current - 1)) if n else 0


def _color_year_view(scene):
    """Colour every zone's spaces by their operative temperature at the frame's hour."""
    data = _year_view.get("data")
    if not data:
        return
    i = _year_view_hour(scene)
    lo, mid, hi = _temp_scale(data["meta"].get("theta_b", 26.0))
    for z, names in zip(data["zones"], _year_view.get("objects", [])):
        t = z["op"][i]
        if t is None:
            continue
        rgb = _temp_color(t, lo, mid, hi)
        for name in names:
            obj = bpy.data.objects.get(name)
            if obj is not None:
                obj.color = (rgb[0], rgb[1], rgb[2], 1.0)


@_persistent
def _year_view_frame_handler(scene, depsgraph=None):
    if scene.bim_query_viz_active and scene.bim_query_colorize_mode == 'year':
        _color_year_view(scene)


def _apply_year_view(context):
    """Switch the viewport to the year view.  Returns (status, message)."""
    global _bim_bem_backup, _bim_bem_shading, _bim_bem_hidden
    scene = context.scene
    if _load_year_view(scene) is None:
        return "CANCELLED", "Run a simulation first - the year view needs its results."
    data = _year_view["data"]
    for obj in scene.objects:
        if obj.name in _bim_bem_hidden:
            obj.hide_viewport = False
    _bim_bem_hidden = set()
    if not scene.bim_query_viz_active:
        _bim_bem_backup = {o.name: tuple(o.color) for o in scene.objects if o.type == 'MESH'}
    for area in context.screen.areas:
        if area.type == 'VIEW_3D':
            shd = area.spaces[0].shading
            if not scene.bim_query_viz_active:
                _bim_bem_shading = {'type': shd.type,
                                    'color_type': getattr(shd, 'color_type', 'MATERIAL')}
            _set_view3d_shading(shd, 'SOLID', 'OBJECT')
            break
    zone_objs = {n for names in _year_view["objects"] for n in names}
    for obj in scene.objects:
        if obj.type == 'MESH' and obj.name not in zone_objs:
            obj.color = (0.7, 0.7, 0.7, 0.1)
        elif obj.name in zone_objs:
            obj.hide_viewport = False
    n = len(data["out"])
    scene.frame_start, scene.frame_end = 1, n
    if not (1 <= scene.frame_current <= n):
        scene.frame_current = 4500                     # early July, a summer afternoon
    scene.bim_query_colorize_mode = 'year'
    scene.bim_query_viz_active = True
    _color_year_view(scene)
    return "FINISHED", (f"Year view: timeline = {n} hours. Scrub the timeline or press "
                        "Space to play.")


def _draw_year_legend(col, scene):
    if not _year_view.get("data"):
        _load_year_view(scene)
    data = _year_view.get("data")
    if not data:
        col.label(text="Run a simulation first.", icon="INFO")
        return
    i = _year_view_hour(scene)
    t = data["time"]
    col.label(text=f"{t['d'][i]} {_MONTH_NAMES[t['m'][i] - 1]}, {t['h'][i] - 1}-{t['h'][i]} h   "
                   f"outdoor {data['out'][i]:.1f} °C", icon="TIME")
    lo, mid, hi = _temp_scale(data["meta"].get("theta_b", 26.0))
    col.label(text=f"Blue {lo:g} °C - grey {mid:g} °C - red {hi:g} °C (operative)", icon="INFO")
    col.label(text="Timeline: frame = hour of the year (Space plays it).", icon="BLANK1")


# --------------------------------------------------------------------------- #
# Registration
# --------------------------------------------------------------------------- #

_classes = (
    BIM_AddonPreferences,
    BIMQueryOpening,
    BIMQueryOrient,
    BIMQueryUsageFilter,
    BIMQuerySpaceItem,
    BIMUValueElement,
    BIMUValueSpaceResult,
    BIMBemFinding,
    BIMBemFillItem,
    BIMBemZoneResult,
    BIM_OT_enable_spatial_decomposition,
    BIM_OT_query_add_selected,
    BIM_OT_query_refresh,
    BIM_OT_query_remove,
    BIM_OT_query_clear,
    BIM_OT_query_toggle_usage,
    BIM_OT_toggle_heated,
    BIM_OT_transform_spaces,
    BIM_OT_delete_zones,
    BIM_OT_export_zones,
    BIM_OT_colorize_spaces,
    BIM_OT_colorize_compliance,
    BIM_OT_colorize_heating,
    BIM_OT_reset_colors,
    BIM_OT_select_space,
    BIM_OT_query_u_values,
    BIM_OT_colorize_u_values,
    BIM_OT_check_bem_readiness,
    BIM_OT_select_elements,
    BIM_OT_colorize_readiness,
    BIM_OT_write_missing_data,
    BIM_OT_remove_filled_data,
    BIM_OT_apply_library_material,
    BIM_OT_save_library_material,
    BIM_OT_choose_usage_profile,
    BIM_OT_write_climate_profiles,
    BIM_OT_preview_bem_surfaces,
    BIM_OT_clear_bem_preview,
    BIM_OT_run_energyplus,
    BIM_OT_cancel_energyplus,
    BIM_OT_open_run_folder,
    BIM_OT_open_report,
    BIM_UL_bem_findings,
    BIM_UL_bem_fill_items,
    BIM_OT_apply_colors,
    BIM_UL_zone_results,
    BIM_UL_query_spaces,
    BIM_UL_compliance,
    BIM_UL_u_value_results,
    BIM_PT_query,
    BIM_PT_visualisation,
    BIM_PT_project_settings,
    BIM_PT_space_transformation,
    BIM_PT_bem_readiness,
    BIM_PT_bem_fill,
    BIM_PT_bem_simulation,
    BIM_PT_extra_tools,
    BIM_PT_summer_overheating,
    BIM_PT_u_value,
)


_last_active_obj = [None]


def _sync_selection_to_list(scene, depsgraph):
    obj = bpy.context.active_object
    if obj is _last_active_obj[0]:
        return
    _last_active_obj[0] = obj
    if obj is None:
        return
    tool, _ = _get_ifc_tools()
    if tool is None:
        return
    el = tool.Ifc.get_entity(obj)
    if el is None or not el.is_a("IfcSpace"):
        return
    gid = el.GlobalId
    for i, item in enumerate(scene.bim_query_spaces):
        if item.global_id == gid:
            scene.bim_query_space_index = i
            break


def register():
    for cls in _classes:
        bpy.utils.register_class(cls)
    bpy.app.handlers.depsgraph_update_post.append(_sync_selection_to_list)
    bpy.app.handlers.frame_change_post.append(_year_view_frame_handler)
    bpy.types.Scene.bim_query_spaces = CollectionProperty(type=BIMQuerySpaceItem)
    bpy.types.Scene.bim_query_space_index = IntProperty(default=0)
    bpy.types.Scene.bim_query_usage_filters = CollectionProperty(type=BIMQueryUsageFilter)
    bpy.types.Scene.bim_query_longname_filters = CollectionProperty(type=BIMQueryUsageFilter)
    bpy.types.Scene.bim_query_group_by = EnumProperty(
        name="Group By",
        description="Field used to group and filter spaces in the Room Selector",
        items=[
            ('usage',    "Usage",     "Group by IfcSpaceType usage label"),
            ('longname', "Long Name", "Group by the space's LongName — useful when usage types are undefined"),
        ],
        default='usage',
        update=_on_group_by_change,
    )
    bpy.types.Scene.bim_query_viz_active = BoolProperty(default=False)
    bpy.types.Scene.bim_spaces_available = BoolProperty(
        name="Spaces Available",
        description="Whether IFC spaces are currently visible in the viewport",
        default=False,
    )
    bpy.types.Scene.bim_query_ranking_metric = EnumProperty(
        name="Ranking Metric",
        description="Metric used to rank spaces in the criticality table",
        items=[
            ('wfr',         "WFR",                "Plain window-to-floor ratio — which rooms have the most glazing?"),
            ('wfr_orient',  "WFR × Orientation",  "WFR weighted by cardinal solar exposure (default)"),
            ('szul',        "S_zul",              "DIN 4108-2 allowable solar factor — lowest = most constrained"),
            ('szul_orient', "S_zul × Orientation","Orientation-weighted WFR divided by S_zul — highest solar risk vs. allowance"),
        ],
        default='szul',
    )
    bpy.types.Scene.bim_query_weight_n  = FloatProperty(name="N",  default=0.2, min=0.0, max=1.0, precision=2)
    bpy.types.Scene.bim_query_weight_ne = FloatProperty(name="NE", default=0.4, min=0.0, max=1.0, precision=2)
    bpy.types.Scene.bim_query_weight_e  = FloatProperty(name="E",  default=0.6, min=0.0, max=1.0, precision=2)
    bpy.types.Scene.bim_query_weight_se = FloatProperty(name="SE", default=0.8, min=0.0, max=1.0, precision=2)
    bpy.types.Scene.bim_query_weight_s  = FloatProperty(name="S",  default=1.0, min=0.0, max=1.0, precision=2)
    bpy.types.Scene.bim_query_weight_sw = FloatProperty(name="SW", default=0.8, min=0.0, max=1.0, precision=2)
    bpy.types.Scene.bim_query_weight_w  = FloatProperty(name="W",  default=0.6, min=0.0, max=1.0, precision=2)
    bpy.types.Scene.bim_query_weight_nw = FloatProperty(name="NW", default=0.4, min=0.0, max=1.0, precision=2)

    # ---- DIN 4108-2 project settings -------------------------------------
    bpy.types.Scene.bim_project_klimaregion = EnumProperty(
        name="Klimaregion",
        description="DIN 4108-2 climate region for the project location",
        items=[('A', "A  (sommerkühle Gebiete)",  "Region A – sommerkühle Gebiete"),
               ('B', "B  (Gemäßigte Gebiete)",   "Region B – gemäßigte Gebiete"),
               ('C', "C  (Sommerheiße Gebiete)", "Region C – sommerheiße Gebiete")],
        default='B',
    )
    bpy.types.Scene.bim_project_nutzung = EnumProperty(
        name="Nutzung",
        description="Building use type",
        items=[('wohn',     "Wohngebäude",       "Residential building"),
               ('nichtwohn',"Nichtwohngebäude",  "Non-residential building")],
        default='wohn',
    )
    bpy.types.Scene.bim_project_nachtlueftung = EnumProperty(
        name="Nachtlüftung",
        description="Night ventilation mode",
        items=[('ohne',   "Ohne",                   "No night ventilation"),
               ('erhoht', "Erhöht (n ≥ 2 h⁻¹)",   "Enhanced night ventilation"),
               ('hoch',   "Hoch (n ≥ 5 h⁻¹)",   "High night ventilation")],
        default='ohne',
    )
    bpy.types.Scene.bim_project_bauart = EnumProperty(
        name="Bauart",
        description="Thermal mass of the construction",
        items=[('leicht', "Leicht", "Lightweight construction"),
               ('mittel', "Mittel", "Medium construction"),
               ('schwer', "Schwer", "Heavyweight construction")],
        default='mittel',
    )
    bpy.types.Scene.bim_project_passive_kuehlung = BoolProperty(
        name="Passive Kühlung",
        description="Passive cooling measures are in place",
        default=False,
    )
    bpy.types.Scene.bim_project_g_value = FloatProperty(
        name="g-Wert",
        description="Total solar energy transmittance of the glazing (g-value)",
        default=0.60, min=0.10, max=0.90, step=10, precision=1,
    )
    bpy.types.Scene.bim_project_frame_override = BoolProperty(
        name="Manual Frame Override",
        description="Override the queried frame share with a custom value",
        default=False,
    )
    bpy.types.Scene.bim_project_frame_fraction = FloatProperty(
        name="Frame Share %",
        description="Percentage of opening area that is frame (not glass)",
        default=20.0, min=0.0, max=50.0, step=10, precision=1, subtype='PERCENTAGE',
    )
    bpy.types.Scene.bim_project_verglasung = EnumProperty(
        name="Verglasung",
        description="Glazing type (only relevant when g > 0.40)",
        items=[('zweifach', "Zweifach",  "Double glazing"),
               ('dreifach', "Dreifach",  "Triple glazing")],
        default='zweifach',
    )
    bpy.types.Scene.bim_project_sonnenschutz = EnumProperty(
        name="Sonnenschutz",
        description="Shading device type per DIN 4108-2 Tab. 7",
        items=[
            ('none',  "Ohne Sonnenschutzvorrichtung",                                 "No shading — F_C = 1.00"),
            ('2_1',   "Innen: weiß / hoch reflektierend, geringe Transparenz",        "F_C: 0.65 / 0.70 / 0.65"),
            ('2_2',   "Innen: helle Farben / geringe Transparenz",                    "F_C: 0.75 / 0.80 / 0.75"),
            ('2_3',   "Innen: dunkle Farben / höhere Transparenz",                    "F_C: 0.90 / 0.90 / 0.85"),
            ('3_1_1', "Außen: Fensterläden / Rollläden ¾ geschlossen",                "F_C: 0.35 / 0.30 / 0.30"),
            ('3_1_2', "Außen: Fensterläden / Rollläden geschlossen",                  "F_C: 0.15 / 0.10 / 0.10"),
            ('3_2_1', "Außen: Jalousie / Raffstore 45° Lamellenstellung",             "F_C: 0.30 / 0.25 / 0.25"),
            ('3_2_2', "Außen: Jalousie / Raffstore 10° Lamellenstellung",             "F_C: 0.20 / 0.15 / 0.15"),
            ('3_3',   "Außen: Markise, parallel zur Verglasung",                      "F_C: 0.30 / 0.25 / 0.25"),
            ('3_4',   "Außen: Vordächer / Markisen allgemein / freist. Lamellen",     "F_C: 0.55 / 0.50 / 0.50"),
        ],
        default='none',
    )
    bpy.types.Scene.bim_query_colorize_mode = EnumProperty(
        name="Colorize Mode",
        description="Choose what the viewport coloring shows",
        items=[('ranking',    "Overheating risk",   "Criticality ranking of the spaces (viridis)"),
               ('compliance', "DIN 4108-2 pass / fail", "Simplified method: S_vorh vs S_zul"),
               ('heating',    "Thermal condition",  "Heated / low-heated / unheated groups"),
               ('zones',      "Thermal zones",      "Zone objects from Transform into Zones"),
               ('uvalues',    "U-values",           "Envelope elements by U-value"),
               ('readiness',  "BEM readiness",      "Worst finding or missing data per element"),
               ('surfaces',   "BEM surfaces (room)", "EnergyPlus surfaces of the selected room"),
               ('results',    "Simulation results", "Zones by a result of the building simulation"),
               ('year',       "Temperature through the year",
                "Timeline = hours of the year; zones coloured by their temperature")],
        default='ranking',
    )
    bpy.types.Scene.bim_transform_standard = EnumProperty(
        name="Standard",
        description="Building physics standard used for space transformation",
        items=[
            ('din_18599_1', "DIN EN 12831-1 / DIN V 18599-1",
             "Zones extend to outer wall face; heated zones include full interior wall at unheated boundary"),
            ('vdi_6020',    "VDI 6020",
             "Zones extend to wall centre (exterior) and inner face (interior same-condition) or midplane (interior heated/unheated)"),
            ('vdi_2078',    "VDI 2078",
             "Zones extend to outer wall face (exterior) and inner face of all interior walls — uniform rule"),
            ('ashrae_140',  "ASHRAE 140-2020",
             "Zones extend to inner wall face (exterior) and midplane of all interior walls — uniform rule"),
        ],
        default='din_18599_1',
    )
    bpy.types.Scene.bim_transform_cross_storey = BoolProperty(
        name="Merge zones across storeys",
        description="Allow spaces on different floors with identical conditioning to form one zone "
                    "(per DIN V 18599-1 / VDI 2078). Disable if separate buildings share a storey "
                    "and should not be merged.",
        default=True,
    )
    bpy.types.Scene.bim_transform_group_by_usage = BoolProperty(
        name="Separate zones by usage type",
        description="Spaces with different IFC usage types form separate zones even when adjacent "
                    "and equally conditioned (per DIN V 18599-1 / VDI 2078). Disable if usage types "
                    "are not reliably modelled.",
        default=True,
    )
    bpy.types.Scene.bim_query_input_expanded = BoolProperty(
        name="Input Parameters",
        description="Expand the DIN 4108-2 input parameters section",
        default=False,
    )
    bpy.types.Scene.bim_query_room_selector_expanded = BoolProperty(
        name="Room Selector",
        description="Expand the room selector list",
        default=False,
    )
    bpy.types.Scene.bim_query_detail_expanded = BoolProperty(
        name="Space Detail",
        description="Expand the selected space detail view",
        default=False,
    )
    bpy.types.Scene.bim_query_compliance_expanded = BoolProperty(
        name="Compliance Check",
        description="Expand the DIN 4108-2 compliance check table",
        default=False,
    )

    # ---- U-value analysis ---------------------------------------------------
    bpy.types.Scene.bim_uval_results = CollectionProperty(type=BIMUValueSpaceResult)
    bpy.types.Scene.bim_uval_defaults_expanded = BoolProperty(
        name="Default U-Values",
        description="Expand the default U-value inputs",
        default=False,
    )
    bpy.types.Scene.bim_uval_detail_expanded = BoolProperty(
        name="Thermal Properties Detail",
        description="Expand the thermal properties detail for the selected space",
        default=True,
    )
    bpy.types.Scene.bim_uval_default_wall = FloatProperty(
        name="Außenwand",
        description="Fallback U-value for external walls not found in model [W/m²K]",
        default=0.28, min=0.05, max=5.0, step=1, precision=2,
    )
    bpy.types.Scene.bim_uval_default_roof = FloatProperty(
        name="Dach",
        description="Fallback U-value for roofs not found in model [W/m²K]",
        default=0.20, min=0.05, max=5.0, step=1, precision=2,
    )
    bpy.types.Scene.bim_uval_default_floor = FloatProperty(
        name="Bodenplatte",
        description="Fallback U-value for ground floors not found in model [W/m²K]",
        default=0.35, min=0.05, max=5.0, step=1, precision=2,
    )
    bpy.types.Scene.bim_uval_default_window = FloatProperty(
        name="Fenster",
        description="Fallback U-value for windows not found in model [W/m²K]",
        default=1.30, min=0.50, max=6.0, step=10, precision=2,
    )
    bpy.types.Scene.bim_uval_default_door = FloatProperty(
        name="Außentür",
        description="Fallback U-value for external doors not found in model [W/m²K]",
        default=1.80, min=0.50, max=6.0, step=10, precision=2,
    )
    bpy.types.Scene.bim_uval_color_min = FloatProperty(
        name="Min U",
        description="U-value mapped to blue (well insulated) end of colorize gradient",
        default=0.10, min=0.0, max=5.0, step=5, precision=2,
    )
    bpy.types.Scene.bim_uval_color_max = FloatProperty(
        name="Max U",
        description="U-value mapped to red (poorly insulated) end of colorize gradient",
        default=2.00, min=0.1, max=10.0, step=10, precision=2,
    )
    bpy.types.Scene.bim_uval_climate_expanded = BoolProperty(
        name="Climate & Thermal Bridges",
        description="Expand the climate and thermal bridge inputs",
        default=False,
    )
    bpy.types.Scene.bim_uval_theta_e = FloatProperty(
        name="θ_e",
        description="Design outdoor temperature θ_e per DIN/TRY data [°C]",
        default=-12.0, min=-30.0, max=20.0, step=10, precision=1,
    )
    bpy.types.Scene.bim_uval_wb_enabled = BoolProperty(
        name="Thermal bridge supplement Δu_WB",
        description="Apply the thermal bridge supplement per DIN EN 12831-1 §6.3.3",
        default=True,
    )
    bpy.types.Scene.bim_uval_delta_u_wb = FloatProperty(
        name="Δu_WB",
        description="Thermal bridge supplement [W/m²K] — 0.05 per DIN EN 12831-1 §6.3.3",
        default=0.05, min=0.0, max=0.5, step=1, precision=3,
    )
    bpy.types.Scene.bim_uval_hdd_enabled = BoolProperty(
        name="Annual estimate (Q_T)",
        description="Also compute annual transmission heat energy Q_T using Heating Degree Days",
        default=False,
    )
    bpy.types.Scene.bim_uval_hdd = FloatProperty(
        name="HDD",
        description="Heating degree days for the site [Kd/a]",
        default=3500.0, min=0.0, max=10000.0, step=100, precision=0,
    )

    # ---- UI state of the restructured panels ---------------------------------
    for _name, _text, _default in (
            ("bim_color_options_expanded", "Options & legend", False),
            ("bim_space_list_expanded", "Space List", False),
            ("bim_spaces_groups_expanded", "Usage Groups", True),
            ("bim_set_climate_expanded", "Climate & Site", False),
            ("bim_set_summer_expanded", "Use & Construction", False),
            ("bim_set_glazing_expanded", "Glazing & Shading", False),
            ("bim_set_rules_expanded", "Modelling Rules", False),
            ("bim_zoning_options_expanded", "Zoning Options", False),
            ("bim_bem_findings_expanded", "Findings", False),
            ("bim_bem_sim_settings_expanded", "Boundary Conditions", False)):
        setattr(bpy.types.Scene, _name, BoolProperty(name=_text, default=_default))
    bpy.types.Scene.bim_color_applied = StringProperty(default="")
    bpy.types.Scene.bim_viz_follow = BoolProperty(
        name="Follow actions",
        description="Set by Show: the visualisation switches with every operation until Reset",
        default=False)

    # ---- Building simulation (milestone 4b) -------------------------------------
    bpy.types.Scene.bim_bem_granularity = EnumProperty(
        name="Granularity", items=_GRANULARITIES, default='room',
        description="What becomes an EnergyPlus zone")
    bpy.types.Scene.bim_bem_cooling = BoolProperty(
        name="Ideal cooling",
        description="Cool to the usage profile's cooling setpoint and report the cooling demand "
                    "(off: rooms float freely in summer)",
        default=False)
    bpy.types.Scene.bim_bem_result_kpi = EnumProperty(
        name="Result", items=[(k, n, u) for k, n, u in _RESULT_KPIS],
        default='heating_kwh_m2', update=_on_result_kpi_change)
    bpy.types.Scene.bim_bem_zone_results = CollectionProperty(type=BIMBemZoneResult)
    bpy.types.Scene.bim_bem_zone_result_index = IntProperty(default=0)
    bpy.types.Scene.bim_bem_building_json = StringProperty(default="")
    bpy.types.Scene.bim_bem_report_path = StringProperty(default="")
    bpy.types.Scene.bim_bem_notes_expanded = BoolProperty(name="Notes", default=False)

    # ---- BEM readiness check ------------------------------------------------
    bpy.types.Scene.bim_bem_findings = CollectionProperty(type=BIMBemFinding)
    bpy.types.Scene.bim_bem_finding_index = IntProperty(default=0)
    bpy.types.Scene.bim_bem_checked = BoolProperty(default=False)
    bpy.types.Scene.bim_bem_requirements_expanded = BoolProperty(
        name="Requirements Tested",
        description="Show every requirement the readiness check tests, with its result",
        default=False,
    )
    bpy.types.Scene.bim_bem_colorize_by = EnumProperty(
        name="Colour By",
        description="What the readiness colours show",
        items=[('severity', "Severity",     "Worst finding per element: red / orange / blue / green"),
               ('count',    "Missing Data", "Number of missing items per element: green, yellow → red")],
        default='severity',
        update=_on_readiness_colorize_by_change,
    )

    # ---- Filling in missing data ---------------------------------------------
    bpy.types.Scene.bim_bem_fill_items = CollectionProperty(type=BIMBemFillItem)
    bpy.types.Scene.bim_bem_fill_index = IntProperty(default=0)
    bpy.types.Scene.bim_bem_fill_tab = EnumProperty(
        name="Category", items=_FILL_CATEGORIES, default='material')
    bpy.types.Scene.bim_bem_library_choice = EnumProperty(
        name="Library Entry",
        description="Material from your library (Blender config folder, bim_to_bem/materials.json)",
        items=_library_material_items)

    # ---- Climate and usage profiles ------------------------------------------
    bpy.types.Scene.bim_bem_epw_path = StringProperty(
        name="Weather File",
        description="EnergyPlus weather file (.epw) for the building site",
        subtype='FILE_PATH',
        update=_on_epw_change,
    )
    bpy.types.Scene.bim_bem_climate_json = StringProperty(default="")   # parsed EPW header
    bpy.types.Scene.bim_bem_profiles_expanded = BoolProperty(
        name="Profile Values",
        description="Show the values of the usage profiles in use",
        default=False,
    )
    bpy.types.Scene.bim_bem_run_status = StringProperty(default="")   # running/done/failed/cancelled
    bpy.types.Scene.bim_bem_run_message = StringProperty(default="")
    bpy.types.Scene.bim_bem_run_dir = StringProperty(default="")
    bpy.types.Scene.bim_bem_result_json = StringProperty(default="")
    bpy.types.Scene.bim_bem_doors_glazed = BoolProperty(
        name="External doors are glazed",
        description=("Simulate external doors as glazed doors (solar gains), as the DIN 4108-2 "
                     "check of this add-on counts them as openings. Off: opaque doors"),
        default=True,
    )
    bpy.types.Scene.bim_bem_day_ventilation = BoolProperty(
        name="Daytime window ventilation",
        description=(f"Increase the air change to {_DAY_VENT_ACH:g} 1/h from 6 to 23 h while the "
                     f"room is above {_DAY_VENT_MIN_TEMP:g} °C and warmer than outside "
                     "(DIN 4108-2 simulation boundary condition)"),
        default=True,
    )
    bpy.types.Scene.bim_bem_party_walls = BoolProperty(
        name="Detect party walls",
        description=("Exterior walls with another space's exterior wall directly behind them "
                     "(e.g. between row houses) are simulated as adiabatic party walls"),
        default=True,
    )
    bpy.types.Scene.bim_bem_ua_expanded = BoolProperty(
        name="UA Breakdown",
        description="Show U-value, area and U·A of every surface to outdoors or ground",
        default=True,
    )
    bpy.types.Scene.bim_bem_preview_summary = StringProperty(default="")
    bpy.types.Scene.bim_bem_preview_warnings = StringProperty(default="")
    bpy.types.Scene.bim_bem_ifc_zones_expanded = BoolProperty(
        name="Written to IFC",
        description="Show the climate record and the usage profile of every zone as stored in the IFC",
        default=True,
    )


def unregister():
    for _p in ("bim_uval_color_max", "bim_uval_color_min",
               "bim_uval_default_door", "bim_uval_default_window",
               "bim_uval_default_floor", "bim_uval_default_roof",
               "bim_uval_detail_expanded",
               "bim_uval_default_wall", "bim_uval_defaults_expanded",
               "bim_uval_climate_expanded", "bim_uval_theta_e",
               "bim_uval_wb_enabled", "bim_uval_delta_u_wb",
               "bim_uval_hdd_enabled", "bim_uval_hdd",
               "bim_query_compliance_expanded",
               "bim_query_detail_expanded",
               "bim_query_room_selector_expanded", "bim_query_input_expanded",
               "bim_query_colorize_mode", "bim_transform_standard",
               "bim_transform_cross_storey", "bim_transform_group_by_usage",
               "bim_project_sonnenschutz", "bim_project_verglasung", "bim_project_g_value",
               "bim_project_frame_override", "bim_project_frame_fraction",
               "bim_project_passive_kuehlung",
               "bim_project_bauart", "bim_project_nachtlueftung",
               "bim_project_nutzung", "bim_project_klimaregion",
               "bim_query_weight_w", "bim_query_weight_s", "bim_query_weight_e",
               "bim_query_weight_n", "bim_query_ranking_metric", "bim_query_viz_active",
               "bim_spaces_available", "bim_query_group_by",
               "bim_bem_findings", "bim_bem_finding_index", "bim_bem_checked",
               "bim_bem_requirements_expanded", "bim_bem_colorize_by",
               "bim_bem_fill_items", "bim_bem_fill_index", "bim_bem_fill_tab",
               "bim_bem_library_choice", "bim_bem_epw_path", "bim_bem_climate_json",
               "bim_bem_profiles_expanded", "bim_bem_ifc_zones_expanded",
               "bim_bem_preview_summary", "bim_bem_preview_warnings",
               "bim_bem_run_status", "bim_bem_run_message", "bim_bem_run_dir",
               "bim_bem_result_json", "bim_bem_ua_expanded", "bim_bem_doors_glazed",
               "bim_bem_party_walls", "bim_bem_day_ventilation",
               "bim_color_options_expanded", "bim_spaces_groups_expanded",
               "bim_space_list_expanded",
               "bim_set_climate_expanded", "bim_set_summer_expanded",
               "bim_set_glazing_expanded", "bim_set_rules_expanded",
               "bim_zoning_options_expanded", "bim_bem_findings_expanded",
               "bim_bem_sim_settings_expanded", "bim_color_applied", "bim_viz_follow",
               "bim_bem_granularity", "bim_bem_cooling", "bim_bem_result_kpi",
               "bim_bem_zone_results", "bim_bem_zone_result_index",
               "bim_bem_building_json", "bim_bem_notes_expanded", "bim_bem_report_path"):
        try: delattr(bpy.types.Scene, _p)
        except: pass
    del bpy.types.Scene.bim_uval_results
    del bpy.types.Scene.bim_query_longname_filters
    del bpy.types.Scene.bim_query_usage_filters
    del bpy.types.Scene.bim_query_space_index
    del bpy.types.Scene.bim_query_spaces
    if _sync_selection_to_list in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(_sync_selection_to_list)
    if _year_view_frame_handler in bpy.app.handlers.frame_change_post:
        bpy.app.handlers.frame_change_post.remove(_year_view_frame_handler)
    for cls in reversed(_classes):
        bpy.utils.unregister_class(cls)


if __name__ == "__main__":
    register()
