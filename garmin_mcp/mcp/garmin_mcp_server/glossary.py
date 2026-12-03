"""What the metric names in cyberjunky's `daily` table mean.

Written from the app's parsing code (src/datasets.py). Metrics not listed here still show up in
list_metrics, with a unit guessed from the name's suffix, so a metric added upstream is never hidden.
"""

METRICS: dict[str, tuple[str, str]] = {
    # Daily summaries
    "steps": ("Steps", "steps"),
    "steps_goal": ("Step goal", "steps"),
    "distance_m": ("Distance walked/run during the day", "m"),
    "floors_up": ("Floors climbed", "floors"),
    "floors_down": ("Floors descended", "floors"),
    "floors_goal": ("Floors goal", "floors"),
    "kcal_total": ("Total calories burned", "kcal"),
    "kcal_active": ("Active calories", "kcal"),
    "kcal_resting": ("Resting calories", "kcal"),
    "hr_min": ("Lowest heart rate of the day", "bpm"),
    "hr_max": ("Highest heart rate of the day", "bpm"),
    "hr_resting": ("Resting heart rate", "bpm"),
    "hr_avg": ("Average heart rate while worn", "bpm"),
    "hr_worn_min": ("Minutes with a heart-rate reading (time worn)", "min"),
    "im_moderate": ("Moderate intensity minutes", "min"),
    "im_vigorous": ("Vigorous intensity minutes", "min"),
    "im_goal": ("Weekly intensity minutes goal", "min"),
    "stress_avg": ("Average stress level", "0-100"),
    "stress_max": ("Highest stress level", "0-100"),
    "stress_rest_s": ("Time at rest (stress 0-25)", "s"),
    "stress_low_s": ("Time at low stress", "s"),
    "stress_medium_s": ("Time at medium stress", "s"),
    "stress_high_s": ("Time at high stress", "s"),
    "stress_activity_s": ("Time in activity (no stress reading)", "s"),
    "bb_min": ("Lowest Body Battery", "0-100"),
    "bb_max": ("Highest Body Battery", "0-100"),
    "bb_charged": ("Body Battery charged during the day", "points"),
    "bb_drained": ("Body Battery drained during the day", "points"),
    "resp_avg": ("Average respiration", "breaths/min"),
    "resp_min": ("Lowest respiration", "breaths/min"),
    "resp_max": ("Highest respiration", "breaths/min"),
    "spo2_avg": ("Average SpO2 (Pulse Ox)", "%"),
    "spo2_min": ("Lowest SpO2", "%"),
    "hydration_ml": ("Water logged", "ml"),
    "hydration_goal_ml": ("Hydration goal", "ml"),
    "sweat_ml": ("Estimated sweat loss", "ml"),
    # Sleep (the night ending on this day)
    "sleep_score": ("Sleep score", "0-100"),
    "sleep_s": ("Total sleep", "s"),
    "sleep_deep_s": ("Deep sleep", "s"),
    "sleep_light_s": ("Light sleep", "s"),
    "sleep_rem_s": ("REM sleep", "s"),
    "sleep_awake_s": ("Awake during the night", "s"),
    "sleep_need_min": ("Sleep need", "min"),
    "sleep_hr": ("Average heart rate during sleep", "bpm"),
    "sleep_rhr": ("Resting heart rate (sleep)", "bpm"),
    "sleep_resp": ("Average respiration during sleep", "breaths/min"),
    "sleep_hrv": ("Average overnight HRV", "ms"),
    "sleep_spo2": ("Average SpO2 during sleep", "%"),
    "sleep_spo2_low": ("Lowest SpO2 during sleep", "%"),
    "sleep_bb": ("Body Battery change during sleep", "points"),
    "skin_temp_c": ("Skin temperature change from baseline", "°C"),
    "restless_moments": ("Restless moments during sleep", "count"),
    "bedtime_h": (
        "Bedtime, as hours after midnight (e.g. 23.5 = 23:30, 24.5 = 00:30)",
        "h",
    ),
    "waketime_h": ("Wake-up time, as hours after midnight", "h"),
    # HRV
    "hrv_night": ("HRV last-night average", "ms"),
    "hrv_weekly": ("HRV 7-day average", "ms"),
    "hrv_5min_high": ("Highest 5-minute HRV last night", "ms"),
    "hrv_low": ("HRV balanced range, lower bound", "ms"),
    "hrv_high": ("HRV balanced range, upper bound", "ms"),
    "hrv_status": ("HRV status: 1 poor, 2 low, 3 unbalanced, 4 balanced", "code"),
    # Training
    "readiness": ("Training readiness", "0-100"),
    "readiness_acute_load": ("Acute load (readiness)", "load"),
    "readiness_recovery_min": ("Recovery time", "min"),
    "readiness_sleep_pct": ("Readiness: sleep factor", "%"),
    "readiness_hrv_pct": ("Readiness: HRV factor", "%"),
    "readiness_stress_pct": ("Readiness: stress history factor", "%"),
    "training_status": ("Training status code (Garmin's numeric status)", "code"),
    "load_acute": ("Acute training load", "load"),
    "load_chronic": ("Chronic training load", "load"),
    "load_acwr": ("Acute:chronic workload ratio", "ratio"),
    "load_acwr_pct": (
        "Acute:chronic workload ratio, as Garmin's percentage of the optimal range",
        "%",
    ),
    "load_weekly": ("Weekly training load", "load"),
    "vo2max": ("VO2 max (running)", "ml/kg/min"),
    "vo2max_cycling": ("VO2 max (cycling)", "ml/kg/min"),
    "race_5k_s": ("Race prediction 5 km", "s"),
    "race_10k_s": ("Race prediction 10 km", "s"),
    "race_half_s": ("Race prediction half marathon", "s"),
    "race_marathon_s": ("Race prediction marathon", "s"),
    "endurance": ("Endurance score", "score"),
    "endurance_max": ("Endurance score, highest of the period", "score"),
    "hill": ("Hill score", "score"),
    "hill_strength": ("Hill score: strength", "score"),
    "hill_endurance": ("Hill score: endurance", "score"),
    "fitness_age": ("Fitness age", "years"),
    "fitness_age_achievable": ("Achievable fitness age", "years"),
    "heat_acclimation": ("Heat acclimation", "%"),
    "altitude_acclimation": ("Altitude acclimation", "m"),
    # Body
    "weight_kg": ("Weight", "kg"),
    "bmi": ("BMI", "kg/m²"),
    "body_fat_pct": ("Body fat", "%"),
    "body_water_pct": ("Body water", "%"),
    "muscle_kg": ("Muscle mass", "kg"),
    "bone_kg": ("Bone mass", "kg"),
    "bp_systolic": ("Blood pressure, systolic", "mmHg"),
    "bp_diastolic": ("Blood pressure, diastolic", "mmHg"),
    "bp_pulse": ("Pulse at blood-pressure reading", "bpm"),
    # Performance data set. The app stores these as Garmin's own field names (numeric_fields in
    # datasets.py), and neither it nor python-garminconnect documents them: the descriptions say only
    # what the names and Garmin's feature names establish, and the scale is not confirmed.
    "running_economy.score": (
        "Running economy: Garmin's score for how efficiently you run (needs a watch and chest strap that"
        " support it). Scale, and whether higher is better, not confirmed from the data",
        "score (scale unconfirmed)",
    ),
    "cycling_ability.aerobicEndurance": (
        "Cycling ability: aerobic endurance rating, from Garmin's power-based cycling ability (power meter"
        " needed). Scale not confirmed from the data",
        "score (scale unconfirmed)",
    ),
    "cycling_ability.aerobicCapacity": (
        "Cycling ability: aerobic capacity rating (see aerobicEndurance). Scale not confirmed from the data",
        "score (scale unconfirmed)",
    ),
    "cycling_ability.anaerobicCapacity": (
        "Cycling ability: anaerobic capacity rating (see aerobicEndurance). Scale not confirmed from the data",
        "score (scale unconfirmed)",
    ),
    # Extras: fetched by the MCP server itself with the app's sign-in (extras.py), not by the app
    "load_low_aerobic": (
        "Low aerobic training load over the last 4 weeks (training load balance)",
        "load",
    ),
    "load_low_aerobic_min": (
        "Low aerobic load: lower end of Garmin's target range",
        "load",
    ),
    "load_low_aerobic_max": (
        "Low aerobic load: upper end of Garmin's target range",
        "load",
    ),
    "load_high_aerobic": (
        "High aerobic training load over the last 4 weeks (training load balance)",
        "load",
    ),
    "load_high_aerobic_min": (
        "High aerobic load: lower end of Garmin's target range",
        "load",
    ),
    "load_high_aerobic_max": (
        "High aerobic load: upper end of Garmin's target range",
        "load",
    ),
    "load_anaerobic": (
        "Anaerobic training load over the last 4 weeks (training load balance)",
        "load",
    ),
    "load_anaerobic_min": (
        "Anaerobic load: lower end of Garmin's target range",
        "load",
    ),
    "load_anaerobic_max": (
        "Anaerobic load: upper end of Garmin's target range",
        "load",
    ),
    "load_chronic_min": ("Chronic load: lower end of Garmin's optimal range", "load"),
    "load_chronic_max": ("Chronic load: upper end of Garmin's optimal range", "load"),
    "fitness_trend": (
        "Fitness trend code from training status (Garmin's numeric code)",
        "code",
    ),
    "moves_detected": (
        "Movement the watch detected on its own (not recorded as activities)",
        "count",
    ),
    "moves_detected_min": (
        "Minutes of movement the watch detected on its own (unit read from Garmin's answer;"
        " not confirmed)",
        "min",
    ),
}

# Other fields of the performance data sets, named <set>.<Garmin field>
_PREFIXES = {
    "running_economy.": "Running economy",
    "cycling_ability.": "Cycling ability",
    "critical_swim_speed.": "Critical swim speed",
    # Extras (extras.py): Garmin's own field names, shapes not documented anywhere
    "running_tolerance.": "Running tolerance",
    "stamina.": "Stamina (running)",
    "ftp_running.": "Running FTP history",
    "ftp_cycling.": "Cycling FTP history",
}

_SUFFIX_UNITS = (
    ("_s", "s"),
    ("_min", "min"),
    ("_h", "h"),
    ("_m", "m"),
    ("_ml", "ml"),
    ("_kg", "kg"),
    ("_pct", "%"),
    ("_c", "°C"),
)


def describe(metric: str) -> dict[str, str]:
    """Description and unit of a metric; unknown metrics get a unit guessed from the suffix."""
    if metric in METRICS:
        text, unit = METRICS[metric]
        return {"description": text, "unit": unit}
    for prefix, name in _PREFIXES.items():
        if metric.startswith(prefix):
            field = metric[len(prefix) :]
            return {
                "description": f"{name}: Garmin's field '{field}' (meaning and unit not confirmed from the data)",
                "unit": "",
            }
    if metric.startswith("ptw_") and "." in metric:
        sport, field = metric[4:].split(".", 1)
        return {
            "description": f"Power-to-weight history, {sport.replace('_', ' ')}: Garmin's field '{field}'"
            " (meaning and unit not confirmed from the data)",
            "unit": "",
        }
    unit = next((u for suffix, u in _SUFFIX_UNITS if metric.endswith(suffix)), "")
    if metric.startswith("kcal_"):
        unit = "kcal"
    return {
        "description": "(no description yet: " + metric.replace("_", " ") + ")",
        "unit": unit,
    }
