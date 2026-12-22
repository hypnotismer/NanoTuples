#!/usr/bin/env bash
set -euo pipefail
if [[ $# != 4 ]]; then
    echo "Usage: $0 <threads> <friend-url> <output-root-url> <tagger>" >&2
    exit 2
fi
threads=$1
input=$2
output=$3
tagger=$4
workdir=${_CONDOR_SCRATCH_DIR:-$PWD}
cd "$workdir"
export HOME="${HOME:-$workdir}"
voms-proxy-info

# Read the small friend locally. Stream only required MiniAOD collections.
xrdcp --nopbar "$input" "$workdir/friend.root"
source /cvmfs/cms.cern.ch/cmsset_default.sh
export SCRAM_ARCH=el9_amd64_gcc12
cmsrel CMSSW_15_0_10
cd CMSSW_15_0_10/src
eval "$(scram runtime -sh)"
mkdir -p PhysicsTools
git clone https://github.com/hypnotismer/NanoTuples.git PhysicsTools/NanoTuples -b nanov15-finetune-xggg
echo "NanoTuples retag revision: $(git -C PhysicsTools/NanoTuples rev-parse HEAD)"
bash PhysicsTools/NanoTuples/submit/build_worker.sh "$threads" "$tagger"

cmsRun PhysicsTools/NanoTuples/submit/retag_cfg.py \
    friend="$workdir/friend.root" output="$workdir/retag.root" \
    mode="$NANO_MODE" tagger="$tagger" threads="$threads" \
    redirector="${NANO_FRIEND_REDIRECTOR:-root://cms-xrd-global.cern.ch/}"
test -s "$workdir/retag.root"
remote=${output#root://}
server=${remote%%/*}
path=${remote#*/}
path=/${path#/}
xrdfs "root://$server" mkdir -p "${path%/*}"
xrdcp --nopbar -f "$workdir/retag.root" "$output"
