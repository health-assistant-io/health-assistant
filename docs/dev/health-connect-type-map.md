# Health Connect type map

The Android app reads Health Connect record classes and emits one bridge
`ClientRecord` per field. This page is the contract between the app's `HcType`
table and the server catalog: the slug, code, coding system, value type, unit
and (for categorical types) the accepted state codes.

The rows below are seeded by `default_catalog.json` and `biomarker_states.json`
in the catalog pack, so a fresh install maps every type without a
`mapping_gaps` entry and without auto-creating a tenant-scoped definition.

## How the server resolves a record

- **LOINC records**: the record carries `coding_system = "loinc"` and the
  server matches `BiomarkerDefinition.code` exactly.
- **Custom records**: the server ignores the custom code for lookup and matches
  the record's `name` (`code.text`) against `BiomarkerDefinition.name` and
  `aliases`, case-insensitively. Send the **Display name** column verbatim.
- **Categorical records**: send `recordType = "categorical"` and a
  `value_codeable_concept` whose first coding is a code/system pair from the
  state table. A `value_type = state` biomarker rejects `value_string`.

Only *resting heart rate* has a LOINC code that can be verified offline
(`40443-4`). Every other row uses the app-owned `custom` coding system with an
`ha-*` code: an unverified LOINC code is never invented. The custom code is
still sent and stored; it simply does not participate in the lookup.

## Type table

| Health Connect record class | `HcType` slug | Definition slug | Display name | Code | Coding system | Value type | Unit | States |
|---|---|---|---|---|---|---|---|---|
| `RestingHeartRateRecord` | `resting-heart-rate` | `resting-heart-rate` | Resting Heart Rate | `40443-4` | `loinc` | `quantity` | `bpm` | — |
| `HeartRateVariabilityRmssdRecord` | `hrv-rmssd` | `hrv-rmssd` | Heart Rate Variability (RMSSD) | `ha-hrv-rmssd` | `custom` | `quantity` | `ms` | — |
| `Vo2MaxRecord` | `vo2-max` | `vo2-max` | VO2 Max | `ha-vo2-max` | `custom` | `quantity` | `mL/min/kg` | — |
| `SleepSessionRecord` (stages) | `sleep-stage` | `sleep-stage` | Sleep Stage | `ha-sleep-stage` | `custom` | `state` | — | `AWAKE`, `LIGHT`, `DEEP`, `REM` |
| `ExerciseSessionRecord` (type) | `exercise-session` | `exercise-session` | Exercise Session Type | `ha-exercise-session` | `custom` | `state` | — | see exercise states |
| `ExerciseSessionRecord` (duration) | `exercise-duration` | `exercise-duration` | Exercise Duration | `ha-exercise-duration` | `custom` | `quantity` | `min` | — |
| `ExerciseSessionRecord` (energy) | `exercise-energy` | `exercise-energy` | Exercise Energy | `ha-exercise-energy` | `custom` | `quantity` | `kcal` | — |
| `SpeedRecord` | `speed` | `speed` | Speed | `ha-speed` | `custom` | `quantity` | `m/s` | — |
| `PowerRecord` | `power` | `power` | Power | `ha-power` | `custom` | `quantity` | `W` | — |
| `FloorsClimbedRecord` | `floors-climbed` | `floors-climbed` | Floors Climbed | `ha-floors-climbed` | `custom` | `quantity` | `count` | — |
| `WheelchairPushesRecord` | `wheelchair-pushes` | `wheelchair-pushes` | Wheelchair Pushes | `ha-wheelchair-pushes` | `custom` | `quantity` | `count` | — |
| `BodyFatRecord` | `body-fat` | `body-fat` | Body Fat Percentage | `ha-body-fat` | `custom` | `quantity` | `%` | — |
| `LeanBodyMassRecord` | `lean-mass` | `lean-mass` | Lean Body Mass | `ha-lean-mass` | `custom` | `quantity` | `kg` | — |
| `BoneMassRecord` | `bone-mass` | `bone-mass` | Bone Mass | `ha-bone-mass` | `custom` | `quantity` | `kg` | — |
| `BasalMetabolicRateRecord` | `basal-metabolic-rate` | `basal-metabolic-rate` | Basal Metabolic Rate | `ha-basal-metabolic-rate` | `custom` | `quantity` | `kcal/day` | — |
| `NutritionRecord` (energy) | `nutrition-energy` | `nutrition-energy` | Nutrition Energy | `ha-nutrition-energy` | `custom` | `quantity` | `kcal` | — |
| `NutritionRecord` (protein) | `nutrition-protein` | `nutrition-protein` | Nutrition Protein | `ha-nutrition-protein` | `custom` | `quantity` | `g` | — |
| `NutritionRecord` (carbs) | `nutrition-carbs` | `nutrition-carbs` | Nutrition Carbohydrates | `ha-nutrition-carbs` | `custom` | `quantity` | `g` | — |
| `NutritionRecord` (fat) | `nutrition-fat` | `nutrition-fat` | Nutrition Fat | `ha-nutrition-fat` | `custom` | `quantity` | `g` | — |
| `HydrationRecord` | `hydration` | `hydration` | Hydration | `ha-hydration` | `custom` | `quantity` | `L` | — |
| `MindfulnessSessionRecord` | `mindfulness` | `mindfulness` | Mindfulness | `ha-mindfulness` | `custom` | `quantity` | `min` | — |
| `MenstruationFlowRecord` | `menstrual-flow` | `menstrual-flow` | Menstrual Flow | `ha-menstrual-flow` | `custom` | `state` | — | `FLOW_LIGHT`, `FLOW_MEDIUM`, `FLOW_HEAVY` |
| `MenstruationPeriodRecord` | `menstrual-period` | `menstrual-period` | Menstrual Period | `ha-menstrual-period` | `custom` | `quantity` | `d` | — |

`count` is the canonical unit for both floors and wheelchair pushes. The app
sends the canonical unit shown here; the server normalises known aliases but
does not guess an unknown unit.

## Categorical state vocabularies

All state codes use the app-owned system URI
`urn:uuid:health-assistant:custom-state`.

### `sleep-stage`

| State slug | Code | Display | Normal |
|---|---|---|---|
| `sleep-awake` | `AWAKE` | Awake | no |
| `sleep-light` | `LIGHT` | Light sleep | yes |
| `sleep-deep` | `DEEP` | Deep sleep | yes |
| `sleep-rem` | `REM` | REM sleep | yes |

### `exercise-session`

| State slug | Code | Display |
|---|---|---|
| `exercise-walking` | `EXERCISE_WALKING` | Walking |
| `exercise-running` | `EXERCISE_RUNNING` | Running |
| `exercise-cycling` | `EXERCISE_CYCLING` | Cycling |
| `exercise-swimming` | `EXERCISE_SWIMMING` | Swimming |
| `exercise-strength-training` | `EXERCISE_STRENGTH_TRAINING` | Strength training |
| `exercise-yoga` | `EXERCISE_YOGA` | Yoga |
| `exercise-hiking` | `EXERCISE_HIKING` | Hiking |
| `exercise-dancing` | `EXERCISE_DANCING` | Dancing |
| `exercise-rowing` | `EXERCISE_ROWING` | Rowing |
| `exercise-elliptical` | `EXERCISE_ELLIPTICAL` | Elliptical |
| `exercise-other` | `EXERCISE_OTHER` | Other exercise |

Health Connect exercise types without a dedicated row above map to
`EXERCISE_OTHER`.

### `menstrual-flow`

| State slug | Code | Display |
|---|---|---|
| `menstrual-flow-light` | `FLOW_LIGHT` | Light flow |
| `menstrual-flow-medium` | `FLOW_MEDIUM` | Medium flow |
| `menstrual-flow-heavy` | `FLOW_HEAVY` | Heavy flow |
