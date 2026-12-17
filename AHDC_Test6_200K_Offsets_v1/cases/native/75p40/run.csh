#!/bin/tcsh -f
# Native tcsh wrapper. No Bash fallback or shell-generated commands.
set script_path = "$0"
set script_dir = "$script_path:h"
if ("$script_dir" == "$script_path") then
    set script_dir = "."
endif
exec python3 "$script_dir/run.py" $argv:q
