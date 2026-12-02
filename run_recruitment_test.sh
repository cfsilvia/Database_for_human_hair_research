#!/usr/bin/env bash

# Run from the project folder regardless of where Bash was opened.
cd -- "$(dirname -- "${BASH_SOURCE[0]}")" || exit 1

recruitment_script="./recruiment_scripts/run_hair_project_recruitment.py"
if [[ ! -f "$recruitment_script" ]]; then
    printf '%s\n' 'Place this launcher in the Hair Project folder next to recruiment_scripts.' >&2
    exit 1
fi

if ! command -v conda >/dev/null 2>&1; then
    printf '%s\n' 'Conda is unavailable in this Git Bash session. Open Git Bash with Conda on PATH and try again.' >&2
    exit 1
fi

conda run --no-capture-output -n hair_database python "$recruitment_script" --draft-limit 1
