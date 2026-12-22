"""Optional capture of the inputs to the AK15 taggers, before Nano rounding."""

import FWCore.ParameterSet.Config as cms


def addAK15Index(process, filename):
    process.TFileService = cms.Service("TFileService", fileName=cms.string(filename))
    process.ak15Index = cms.EDAnalyzer(
        "AK15IndexProducer",
        raw=cms.InputTag("updatedPatJetsAK15WithCustomTagger"),
        finalJets=process.ak15Table.src,
        candidates=cms.InputTag("packedPFCandidates"),
    )
    process.ak15IndexPath = cms.Path(process.ak15Index)
    process.schedule.append(process.ak15IndexPath)
    return process
