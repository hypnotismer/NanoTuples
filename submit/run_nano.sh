#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 4 && $# -ne 5 ]]; then
    echo "Usage: $0 <events> <threads> <input> <output-root-url> [lumi-ranges]" >&2
    exit 2
fi

: "${NANO_MODE:?Use one of the year/mode-specific run-*-2024*.sh scripts}"
: "${NANO_OUTPUT_KIND:?Output kind is not set}"
: "${NANO_ERA:?Era is not set}"
: "${NANO_CONDITIONS:?Conditions are not set}"
: "${NANO_CONTENT:?Event content is not set}"
: "${NANO_CUSTOMISE:?Customise function is not set}"
if [[ "$NANO_MODE" != mc && "$NANO_MODE" != data ]]; then
    echo "NANO_MODE must be mc or data" >&2
    exit 2
fi
if [[ "$NANO_OUTPUT_KIND" != full && "$NANO_OUTPUT_KIND" != slim && "$NANO_OUTPUT_KIND" != friend ]]; then
    echo "NANO_OUTPUT_KIND must be full, slim or friend" >&2
    exit 2
fi
if [[ "$NANO_OUTPUT_KIND" == friend && -z "${NANO_OFFICIAL_DATASETS:-}" ]]; then
    echo "Friend output needs NANO_OFFICIAL_DATASETS; regenerate the friend JDL" >&2
    exit 2
fi
events=$1
threads=$2
filein=$3
fileout=$4
lumis=${5:-}
driver_events=$events
if [[ -n "$lumis" ]]; then
    if [[ "$NANO_MODE" != data || "$NANO_OUTPUT_KIND" != friend ]]; then
        echo "Lumi selection is only supported by data friend jobs" >&2
        exit 2
    fi
    if [[ ! "$lumis" =~ ^[0-9]+:[0-9]+-[0-9]+:[0-9]+(\+[0-9]+:[0-9]+-[0-9]+:[0-9]+)*$ ]]; then
        echo "Invalid lumi selection: $lumis" >&2
        exit 2
    fi
    # Process complete selected lumis; check their DBS event count afterwards.
    driver_events=-1
fi

workdir=${_CONDOR_SCRATCH_DIR:-$PWD}
cd "$workdir"
if [[ -z "${HOME:-}" ]]; then
    export HOME="$workdir"
fi
voms-proxy-info

source /cvmfs/cms.cern.ch/cmsset_default.sh
export SCRAM_ARCH=el9_amd64_gcc12
cmsrel CMSSW_15_0_10
cd CMSSW_15_0_10/src
eval "$(scram runtime -sh)"

mkdir -p PhysicsTools
git clone https://github.com/hypnotismer/NanoTuples.git PhysicsTools/NanoTuples -b nanov15-finetune-xggg
echo "NanoTuples production revision: $(git -C PhysicsTools/NanoTuples rev-parse HEAD)"

bash PhysicsTools/NanoTuples/submit/build_worker.sh "$threads" GloParTv2 Xggg

if [[ "$NANO_MODE" == mc ]]; then
    mode_flag=--mc
else
    mode_flag=--data
fi

# Private signal files are small. Use the same local replica for cmsRun
# and EventAuxiliary, and keep the original remote URL for later retagging.
driver_input=$filein
index_input=()
if [[ "$NANO_OUTPUT_KIND" == full && "${NANO_SAVE_AK15_INDEX:-0}" == 1 && "$filein" == root://*/store/user/* ]]; then
    xrdcp --nopbar "$filein" "$workdir/input_mini.root"
    driver_input="file:$workdir/input_mini.root"
    index_input=(--local-mini "$workdir/input_mini.root")
fi

cmsDriver.py \
    "$mode_flag" \
    -n "$driver_events" \
    --nThreads "$threads" \
    --python_filename "$workdir/nano_cfg.py" \
    --eventcontent "$NANO_CONTENT" \
    --datatier "$NANO_CONTENT" \
    --conditions "$NANO_CONDITIONS" \
    --step NANO \
    --scenario pp \
    --era "$NANO_ERA" \
    --customise "$NANO_CUSTOMISE" \
    --filein "$driver_input" \
    --fileout "file:$workdir/nano.root" \
    --no_exec

if [[ -n "$lumis" ]]; then
    python3 - "$workdir/nano_cfg.py" "$lumis" <<'LUMIPY'
import sys
with open(sys.argv[1], "a") as config:
    config.write("\nprocess.source.lumisToProcess = cms.untracked.VLuminosityBlockRange(*" +
                 repr(sys.argv[2].split("+")) + ")\n")
LUMIPY
fi

recovery_options=()
if [[ "$NANO_OUTPUT_KIND" == friend ]]; then
    if [[ "$NANO_MODE" == data ]]; then
        # Keep the original config for the rare unmatched data rows.
        cp "$workdir/nano_cfg.py" "$workdir/data_full_cfg.py"
        recovery_options=(--data-config "$workdir/data_full_cfg.py")
    fi
    cat >> "$workdir/nano_cfg.py" <<'PYCFG'

from PhysicsTools.NanoTuples.ak15Only_cff import configureAK15Only
configureAK15Only(process)
PYCFG
fi

index_options=()
if [[ "$NANO_OUTPUT_KIND" != slim && "${NANO_SAVE_AK15_INDEX:-0}" == 1 ]]; then
    export AK15_CAPTURE="$workdir/ak15_capture.root"
    cat >> "$workdir/nano_cfg.py" <<'PYCFG'

import os
from PhysicsTools.NanoTuples.ak15Index_cff import addAK15Index
addAK15Index(process, os.environ["AK15_CAPTURE"])
PYCFG
    index_options=(--ak15-index "$AK15_CAPTURE")
fi
cmsRun "$workdir/nano_cfg.py"
test -s "$workdir/nano.root"
output_file="$workdir/nano.root"
if [[ "$NANO_OUTPUT_KIND" == slim ]]; then
    python3 PhysicsTools/NanoTuples/python/slim_nano.py "$output_file" "$workdir/nano_slim.root"
    test -s "$workdir/nano_slim.root"
    output_file="$workdir/nano_slim.root"
    rm "$workdir/nano.root"
elif [[ "$NANO_OUTPUT_KIND" == friend ]]; then
    IFS=',' read -r -a official_datasets <<< "$NANO_OFFICIAL_DATASETS"
    friend_options=(--miniaod "$filein" --scratch "$workdir"
                    --redirector "${NANO_FRIEND_REDIRECTOR:-root://cms-xrd-global.cern.ch/}")
    for dataset in "${official_datasets[@]}"; do
        friend_options+=(--official-dataset "$dataset")
    done
    if (( events >= 0 )); then
        friend_options+=(--expected-events "$events")
    fi
    if [[ -n "$lumis" ]]; then
        friend_options+=(--lumi-ranges "$lumis")
    fi
    python3 PhysicsTools/NanoTuples/python/partition_friend_nano.py \
        "$output_file" "$workdir/nano_friend.root" "${friend_options[@]}" "${index_options[@]}" "${recovery_options[@]}"
    test -s "$workdir/nano_friend.root"
    output_file="$workdir/nano_friend.root"
    rm "$workdir/nano.root"
elif [[ "${NANO_SAVE_AK15_INDEX:-0}" == 1 ]]; then
    python3 PhysicsTools/NanoTuples/python/full_nano_index.py \
        "$output_file" "$AK15_CAPTURE" "$filein" "$NANO_MODE" "$events" "${index_input[@]}"
fi

remote=${fileout#root://}
server=${remote%%/*}
remote_path=${remote#*/}
if [[ "$remote_path" != /* ]]; then
    remote_path="/$remote_path"
fi
xrdfs "root://$server" mkdir -p "${remote_path%/*}"
xrdcp --nopbar -f "$output_file" "$fileout"
