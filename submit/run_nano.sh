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

# Official CMSSW fix for null transport information in XRootD error reports.
# cms-sw/cmssw#51162, backport of #49704; keep CMSSW_15_0_10 otherwise unchanged.
mkdir -p Utilities/XrdAdaptor
cp -r "$CMSSW_RELEASE_BASE/src/Utilities/XrdAdaptor/BuildFile.xml" \
      "$CMSSW_RELEASE_BASE/src/Utilities/XrdAdaptor/interface" \
      "$CMSSW_RELEASE_BASE/src/Utilities/XrdAdaptor/src" \
      "$CMSSW_RELEASE_BASE/src/Utilities/XrdAdaptor/plugins" Utilities/XrdAdaptor/
patch --batch -p1 < PhysicsTools/NanoTuples/patches/xrdadaptor-pointer-safety.patch

wget https://zkou.web.cern.ch/tmp/V02_xggg_finetune/model_opset14.onnx \
    -O PhysicsTools/NanoTuples/data/InclParticleTransformer-MD/ak15/V02_xggg_finetune/model.onnx
wget https://coli.web.cern.ch/coli/repo/NanoTuples_data/InclParticleTransformer-MD/ak15/V02/model.onnx \
    -O PhysicsTools/NanoTuples/data/InclParticleTransformer-MD/ak15/V02/model.onnx

scram b -j "$threads"

if [[ "$NANO_MODE" == mc ]]; then
    mode_flag=--mc
else
    mode_flag=--data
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
    --filein "$filein" \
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
    python3 PhysicsTools/NanoTuples/python/partition_friend_nano.py \
        "$output_file" "$workdir/nano_friend.root" "${friend_options[@]}"
    test -s "$workdir/nano_friend.root"
    output_file="$workdir/nano_friend.root"
    rm "$workdir/nano.root"
fi

remote=${fileout#root://}
server=${remote%%/*}
remote_path=${remote#*/}
if [[ "$remote_path" != /* ]]; then
    remote_path="/$remote_path"
fi
xrdfs "root://$server" mkdir -p "${remote_path%/*}"
xrdcp --nopbar -f "$output_file" "$fileout"
