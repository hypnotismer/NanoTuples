#!/usr/bin/env bash
# Run in CMSSW/src after the worker has cloned NanoTuples.
set -euo pipefail
threads=$1
shift

# Official CMSSW fix for null transport information in XRootD error reports.
# cms-sw/cmssw#51162, backport of #49704; keep CMSSW_15_0_10 otherwise unchanged.
mkdir -p Utilities/XrdAdaptor
cp -r "$CMSSW_RELEASE_BASE/src/Utilities/XrdAdaptor/BuildFile.xml" \
      "$CMSSW_RELEASE_BASE/src/Utilities/XrdAdaptor/interface" \
      "$CMSSW_RELEASE_BASE/src/Utilities/XrdAdaptor/src" \
      "$CMSSW_RELEASE_BASE/src/Utilities/XrdAdaptor/plugins" Utilities/XrdAdaptor/
patch --batch -p1 < PhysicsTools/NanoTuples/patches/xrdadaptor-pointer-safety.patch

python3 PhysicsTools/NanoTuples/python/newTagger/ak15_models.py "$@"
scram b -j "$threads"
