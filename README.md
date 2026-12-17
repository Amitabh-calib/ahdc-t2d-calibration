# ALERT AHDC time-to-distance calibration

Amitabh Biswas • New Mexico State University • CLAS12 ALERT calibration service work • Run 022522

The calibration maps a measured drift time to a distance from a sense wire. This repository compares the original reconstruction and fitting software with a locally corrected build on the same first 200,000 records of a duplicate-checked non-merged sample.

## Test6 workflow

1. [Validate the supplied time offsets](AHDC_Test6_200K_Offsets_v1/verify_tables.py). Each build uses Default, Peak−60 and 75P−40. Wires absent from a supplied table retain the database value. The second transition width stays at 10 ns for all 576 wires.
2. [Reconstruct each baseline](AHDC_Test6_200K_Offsets_v1/run.py) before fitting. Each baseline feeds Gaussian slices, direct Gaussian and Cauchy fits. For each method, fit distance = DOCA − residual from the preceding reconstruction, apply the accepted calibration and reconstruct again. Repeat five times. DOCA means distance of closest approach.
3. [Collect the summaries](Collect_Test6_T2D.py) and [plot inputs](Collect_Test6_PlotRows.py). Compare the two builds at the same T0, method and reconstruction stage. Six baselines and 90 recooks give 96 datasets.
4. [Check common hits](Test6_Light_v1/README.md). Track selection can change. The paired comparison matches the source record and associated raw hits before computing residual RMS on shared eligible hits.

| Source | Purpose |
|---|---|
| [Native cases](AHDC_Test6_200K_Offsets_v1/cases/native) | Original coatjava 14.2.0 environment and GROOT fitting |
| [Corrected cases](AHDC_Test6_200K_Offsets_v1/cases/corrected) · [overlay](AHDC_Test6_200K_Offsets_v1/correction_overlay.py) | Isolated local corrections for comparison |
| [Fitting](AHDC_Test6_200K_Offsets_v1/Corrections/fitting/diffs) · [reconstruction](AHDC_Test6_200K_Offsets_v1/Corrections/reconstruction/diffs) · [pipeline](AHDC_Test6_200K_Offsets_v1/Corrections/pipeline/diffs) | Source differences for review |
| [Error audit](AHDC_Test6_Error_Audit_v1) · [paired reconstruction](AHDC_Test6_400K_Correction_Test_v1) | Separate 400,000-record diagnostics |

## Checks and use

Run `sh check.sh` with Python 3.9+ for offline checks. See [source scope](SCOPE.md) before attempting farm execution. The complete 200K pack runs from Run_022522 with `sh AHDC_Test6_200K_Offsets_v1/run.sh --status` for read-only status and `sh AHDC_Test6_200K_Offsets_v1/run.sh --start --arm Native` or `sh AHDC_Test6_200K_Offsets_v1/run.sh --start --arm Corrected` for execution. The collectors read the six exported archives. The 400K diagnostic is separate from the iterative fits. Local corrections are experimental and do not constitute a collaboration calibration release.
The local launcher check runs seven tests. The two additional integrity checks need the original T0 tables and full package manifest.
