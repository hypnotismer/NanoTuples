#include <algorithm>
#include <memory>
#include <vector>

#include "DataFormats/BTauReco/interface/JetTag.h"
#include "DataFormats/Common/interface/View.h"
#include "FWCore/Framework/interface/Event.h"
#include "FWCore/Framework/interface/MakerMacros.h"
#include "FWCore/Framework/interface/one/EDAnalyzer.h"
#include "FWCore/ParameterSet/interface/ParameterSet.h"
#include "TFile.h"
#include "TObjString.h"
#include "TTree.h"

// Only buffer the new scores until the original friend order can be written.
class AK15RetagTableProducer : public edm::one::EDAnalyzer<> {
  struct Result {
    edm::EventID id;
    std::vector<float> scores;
    bool filled = false;
  };
  edm::EDGetTokenT<edm::View<reco::Jet>> jets_;
  edm::EDGetTokenT<unsigned int> slot_;
  std::vector<edm::EDGetTokenT<reco::JetTagCollection>> tags_;
  std::vector<std::string> names_;
  std::string output_, metadata_;
  unsigned int events_, maxJets_ = 1;
  std::vector<Result> results_;

public:
  explicit AK15RetagTableProducer(edm::ParameterSet const& cfg)
      : jets_(consumes<edm::View<reco::Jet>>(cfg.getParameter<edm::InputTag>("jets"))),
        slot_(consumes<unsigned int>(cfg.getParameter<edm::InputTag>("slot"))),
        output_(cfg.getParameter<std::string>("output")),
        metadata_(cfg.getParameter<std::string>("metadata")),
        events_(cfg.getParameter<unsigned int>("events")),
        results_(events_ + cfg.getParameter<unsigned int>("missing")) {
    for (auto const& tag : cfg.getParameter<std::vector<edm::InputTag>>("tags")) {
      tags_.push_back(consumes<reco::JetTagCollection>(tag));
      names_.push_back(cfg.getParameter<std::string>("prefix") + tag.instance());
    }
    if (names_.empty())
      throw cms::Exception("AK15Retag") << "No requested model outputs";
  }

  void analyze(edm::Event const& e, edm::EventSetup const&) override {
    auto& result = results_.at(e.get(slot_));
    if (result.filled)
      throw cms::Exception("AK15Retag") << "Repeated MiniAOD event " << e.id();
    auto jets = e.getHandle(jets_);
    maxJets_ = std::max<unsigned int>(maxJets_, jets->size());
    result.id = e.id();
    result.scores.reserve(jets->size() * tags_.size());
    for (auto const& token : tags_) {
      auto const& scores = e.get(token);
      if (scores.size() != jets->size())
        throw cms::Exception("AK15Retag") << "Jet/score count mismatch in " << e.id();
      for (size_t j = 0; j < jets->size(); ++j)
        result.scores.push_back(scores[edm::RefToBase<reco::Jet>(jets, j)]);
    }
    result.filled = true;
  }

  void writeRows(char const* name, size_t start, size_t end) const {
    UInt_t run, lumi;
    ULong64_t event;
    Int_t count;
    std::vector<float> buffer(maxJets_ * tags_.size());
    TTree tree(name, "AK15 retag scores in friend order");
    tree.Branch("run", &run);
    tree.Branch("luminosityBlock", &lumi);
    tree.Branch("event", &event);
    tree.Branch("nAK15Puppi", &count);
    for (size_t k = 0; k < names_.size(); ++k)
      tree.Branch(names_[k].c_str(), &buffer[k * maxJets_], (names_[k] + "[nAK15Puppi]/F").c_str());
    for (size_t i = start; i < end; ++i) {
      auto const& row = results_[i];
      if (!row.filled)
        throw cms::Exception("AK15Retag") << "Missing source event for " << name << " row " << i - start;
      run = row.id.run();
      lumi = row.id.luminosityBlock();
      event = row.id.event();
      count = row.scores.size() / tags_.size();
      for (size_t k = 0; k < tags_.size(); ++k)
        std::copy_n(row.scores.begin() + k * count, count, buffer.begin() + k * maxJets_);
      if (tree.Fill() < 0)
        throw cms::Exception("AK15Retag") << "Cannot fill " << name;
    }
    if (tree.Write() <= 0)
      throw cms::Exception("AK15Retag") << "Cannot write " << name;
  }

  void endJob() override {
    TDirectory::TContext context;
    TFile file(output_.c_str(), "RECREATE", "", 209);
    if (file.IsZombie())
      throw cms::Exception("AK15Retag") << "Cannot open " << output_;
    writeRows("Events", 0, events_);
    if (results_.size() > events_)
      writeRows("MissingEvents", events_, results_.size());
    TObjString metadata(metadata_.c_str());
    if (metadata.Write("NanoTuplesRetag") <= 0)
      throw cms::Exception("AK15Retag") << "Cannot write metadata";
    file.Close();
    if (file.TestBit(TFile::kWriteError))
      throw cms::Exception("AK15Retag") << "Failed to close output";
  }
};

DEFINE_FWK_MODULE(AK15RetagTableProducer);
