"""cmsRun retag_cfg.py friend=/path/indexed.root tagger=Xggg output=retag.root"""

import json
import subprocess
from pathlib import Path

import FWCore.ParameterSet.Config as cms
from FWCore.ParameterSet.VarParsing import VarParsing
from Configuration.AlCa.GlobalTag import GlobalTag
from Configuration.Eras.Era_Run3_2024_cff import Run3_2024
from PhysicsTools.NanoTuples.ak15Retag_cff import addAK15Retag
from PhysicsTools.NanoTuples.friend_dbs import uri

args = VarParsing()
for name, default, doc in (
    ("friend", "", "Indexed friend ROOT path"),
    ("tagger", "", "AK15 model name"),
    ("output", "retag.root", "Local score file"),
    ("mini", "", "Optional local replica or alternate URI of the identical MiniAOD"),
    ("mode", "", "Expected sample type, mc or data"),
    ("redirector", "root://cms-xrd-global.cern.ch/", "MiniAOD redirector"),
    ("threads", 1, "Concurrent streams"),
):
    kind = args.varType.int if name == "threads" else args.varType.string
    args.register(name, default, args.multiplicity.singleton, kind, doc)
args.parseArguments()
if not args.friend or not args.tagger:
    raise ValueError("Specify friend=... tagger=...")
# Keep PyROOT and its interpreter outside the cmsRun configuration process.
report = json.loads(subprocess.check_output(
    ["python3", "-m", "PhysicsTools.NanoTuples.friend_index", args.friend]))
mode = report.get("mode") or report["miniaod"].split("/")[2]
if mode not in ("mc", "data") or args.mode and mode != args.mode:
    raise ValueError("Friend sample type does not match the requested mode")
mini = args.mini or uri(report["miniaod"], args.redirector)
if mini.startswith("file:"):
    mini = mini[5:]
if Path(args.output).resolve() in (Path(args.friend).resolve(), Path(mini).resolve()):
    raise ValueError("Retag output would overwrite its input")
metadata = dict(tagger=args.tagger, friend_uuid=report["friend_uuid"],
                raw_mini_uuid=report["raw_mini_uuid"], miniaod=report["miniaod"])


process = cms.Process("RETAG", Run3_2024)
process.load("Configuration.StandardSequences.Services_cff")
process.load("FWCore.MessageService.MessageLogger_cfi")
process.MessageLogger.cerr.FwkReport.reportEvery = 1000
process.load("Configuration.StandardSequences.GeometryRecoDB_cff")
process.load("Configuration.StandardSequences.MagneticField_cff")
process.load("TrackingTools.TransientTrack.TransientTrackBuilder_cfi")
process.load("Configuration.StandardSequences.FrontierConditions_GlobalTag_cff")
conditions = "150X_mcRun3_2024_realistic_v2" if mode == "mc" else "150X_dataRun3_v2"
process.GlobalTag = GlobalTag(process.GlobalTag, conditions, "")
process.options = cms.untracked.PSet(numberOfThreads=cms.untracked.uint32(args.threads))
process.source = cms.Source("PoolSource", fileNames=cms.untracked.vstring(
    mini if mini.startswith("root://") else "file:" + mini),
    delayReadingEventProducts=cms.untracked.bool(True),
    duplicateCheckMode=cms.untracked.string("noDuplicateCheck"))
# Skip unrelated lumis in partial productions. Within a lumi the restorer
# accepts only the verified entries and routes them to their original rows.
if not report["retag_lumis"]:
    process.maxEvents = cms.untracked.PSet(input=cms.untracked.int32(0))
elif report["friend_events"] + report["full_events"] < report["raw_mini_events"]:
    process.source.lumisToProcess = cms.untracked.VLuminosityBlockRange(
        *[f"{r}:{l}-{r}:{l}" for r, l in report["retag_lumis"]])
addAK15Retag(process, args.friend, mini, report, args.tagger, args.output, metadata)
