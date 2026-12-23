"""Restrict a customized Nano job to AK15 and run/lumi metadata."""

import FWCore.ParameterSet.Config as cms


def configureAK15Only(process):
    # setupAK15 already associated the AK15 and PAT tasks with the schedule.
    # Drop the standard path and request only the tables the friend needs.
    process.schedule.remove(process.nanoAOD_step)
    if hasattr(process, "NANOAODSIMoutput"):
        output = process.NANOAODSIMoutput
        # Keeping just the run product does not trigger per-event accumulation.
        process.friendMetadata = cms.Path(
            process.genWeightsTable, cms.Task(process.nanoMetadata, process.genFilterTable))
    else:
        output = process.NANOAODoutput
        process.friendMetadata = cms.Path(process.lhcInfoTable, cms.Task(process.nanoMetadata))
    process.schedule.insert(0, process.friendMetadata)
    output.outputCommands = cms.untracked.vstring(
        "drop *",
        "keep nanoaodFlatTable_ak15*Table_*_*",
        "keep nanoaodFlatTable_gen*AK15Table_*_*",
        "keep nanoaodFlatTable_lhcInfoTable_*_*",
        "keep nanoaodFlatTable_genFilterTable_*_*",
        "keep nanoaodMergeableCounterTable_*Table_*_*",
        "keep nanoaodUniqueString_nanoMetadata_*_*",
    )
