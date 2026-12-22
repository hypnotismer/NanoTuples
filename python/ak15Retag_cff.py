"""Restore jets from an indexed friend and run just the selected AK15 model."""

from importlib import import_module
import json
import FWCore.ParameterSet.Config as cms

from PhysicsTools.NanoTuples.newTagger.ak15_models import MODELS


def addAK15Retag(process, friend, mini, report, tagger, output, metadata):
    model = MODELS[tagger]
    cff = import_module("PhysicsTools.NanoTuples.newTagger." + model.module)
    counts = dict(events=cms.uint32(report["friend_events"]), missing=cms.uint32(report["full_events"]))
    process.restoredAK15 = cms.EDFilter(
        "AK15JetRestorer", index=cms.string(friend), mini=cms.string(mini),
        candidates=cms.InputTag("packedPFCandidates"), uuid=cms.string(report["raw_mini_uuid"]),
        miniEvents=cms.int64(report["raw_mini_events"]), **counts,
    )
    process.ak15RetagInfos = getattr(cff, model.producer + "TagInfos").clone(
        jets="restoredAK15", pf_candidates="packedPFCandidates", lost_tracks="lostTracks",
        vertices="offlineSlimmedPrimaryVertices", secondary_vertices="slimmedSecondaryVertices",
        puppi_value_map="", vertex_associator="",
    )
    process.ak15RetagScores = getattr(cff, model.producer + "JetTags").clone(src="ak15RetagInfos")
    process.ak15RetagTable = cms.EDAnalyzer(
        "AK15RetagTableProducer", jets=cms.InputTag("restoredAK15"), slot=cms.InputTag("restoredAK15", "row"),
        tags=cms.VInputTag(*[cms.InputTag("ak15RetagScores", name) for name in process.ak15RetagScores.flav_names]),
        prefix=cms.string("AK15Puppi_" + tagger + "_"), output=cms.string(output),
        metadata=cms.string(json.dumps(metadata)), **counts,
    )
    process.retag = cms.Path(process.restoredAK15 + process.ak15RetagInfos +
                             process.ak15RetagScores + process.ak15RetagTable)
