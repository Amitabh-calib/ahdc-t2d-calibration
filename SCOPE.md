# Source and reproducibility

This repository documents analysis software for the NMSU contribution to ALERT calibration. The source is organized by run pack. Use the top-level check script for local validation. A full reconstruction requires the original controlled farm inputs and runtime.

The study drivers, observers, tests and local patches are included for review. Run paths are examples. The code relies on [Jefferson Lab coatjava](https://github.com/JeffersonLab/coatjava), [CCDB](https://github.com/JeffersonLab/ccdb) and the GROOT fitting tools distributed with the study runtime. Existing code and patch context remain attributable to their respective authors. Local patches describe experimental changes. No upstream acceptance is implied.

HIPO records, numerical calibration tables, database snapshots, third-party source trees, JARs, verification receipts and generated results are excluded. Pack-specific configuration hashes and run checks must be preserved in the original execution environment. Do not replace a running job's source with this review copy or bypass its checks.

The manifest below gives the original archive digests for collaborators with access. Verify the complete archive using `shasum -a 256 filename.zip` before extraction. Restore the original package in its documented run location and use its own setup instructions. The examples in this repository cannot substitute for the complete package.

## Original ZIPs and SHA-256

- `AHDC_Test6_200K_Offsets_v1.zip`  
  `7e3def9d6c9409df8e89073c84f970188f6463eed85e0cc7decdc4647ca26122`
- `AHDC_Test6_400K_Correction_Test_v1.zip`  
  `dcebdb5e1088a08115053c45419b4d652543958e12b16a794c5237fd8e39d471`
- `AHDC_Test6_Error_Audit_v1.zip`  
  `dd076f261212b588d27a8c1076525f5b7beef62bd35cd24d55b78fdda326a600`
- `Test6_Light_v1.zip`  
  `56cef3710367bfe8981658a25959b74e3e127026b2ffbf382fbcbdfab92c97e6`
