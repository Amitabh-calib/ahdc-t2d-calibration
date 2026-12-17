#!/bin/sh
set -eu
cd "$(dirname "$0")/AHDC_Test6_200K_Offsets_v1"
python3 -B tests/test_outer_runner.py \
 ParentContracts.test_six_unique_work_directories_and_fixed_source \
 ParentContracts.test_read_only_status_creates_no_directories \
 ParentContracts.test_lock_prevents_duplicate_coordinator \
 ParentContracts.test_atomic_json_rejects_nonfinite \
 ParentContracts.test_source_stat_detects_content_replacement \
 ParentContracts.test_failed_command_preserves_log_and_raises \
 ParentContracts.test_sigterm_cleans_active_setup_child
