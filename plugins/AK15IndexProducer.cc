#include <set>
#include "CommonTools/UtilAlgos/interface/TFileService.h"
#include "DataFormats/PatCandidates/interface/Jet.h"
#include "DataFormats/PatCandidates/interface/PackedCandidate.h"
#include "FWCore/Framework/interface/Event.h"
#include "FWCore/Framework/interface/MakerMacros.h"
#include "FWCore/Framework/interface/one/EDAnalyzer.h"
#include "FWCore/ParameterSet/interface/ParameterSet.h"
#include "FWCore/ServiceRegistry/interface/Service.h"
#include "TTree.h"

// Temporary tree. Its fill order can differ from the Nano output on multiple streams.
class AK15IndexProducer : public edm::one::EDAnalyzer<edm::one::SharedResources> {
public:
  explicit AK15IndexProducer(edm::ParameterSet const& cfg)
      : raw_(consumes<pat::JetCollection>(cfg.getParameter<edm::InputTag>("raw"))),
        final_(consumes<pat::JetCollection>(cfg.getParameter<edm::InputTag>("finalJets"))),
        pf_(consumes<pat::PackedCandidateCollection>(cfg.getParameter<edm::InputTag>("candidates"))) {
    usesResource(TFileService::kSharedResource);
    tree_ = edm::Service<TFileService>()->make<TTree>("AK15Index", "AK15 inputs in final jet order");
    tree_->Branch("run", &run_);
    tree_->Branch("luminosityBlock", &lumi_);
    tree_->Branch("event", &event_);
    tree_->Branch("AK15Puppi_nConstituents", &counts_);
    tree_->Branch("AK15Puppi_constituentIdx", &keys_);
    tree_->Branch("AK15Puppi_rawPx", &px_);
    tree_->Branch("AK15Puppi_rawPy", &py_);
    tree_->Branch("AK15Puppi_rawPz", &pz_);
    tree_->Branch("AK15Puppi_rawE", &energy_);
  }

  void analyze(edm::Event const& e, edm::EventSetup const&) override {
    auto const& jets = e.get(raw_);
    auto const& finalJets = e.get(final_);
    auto pf = e.getHandle(pf_);
    run_ = e.id().run();
    lumi_ = e.id().luminosityBlock();
    event_ = e.id().event();
    counts_.clear();
    keys_.clear();
    px_.clear();
    py_.clear();
    pz_.clear();
    energy_.clear();
    // JEC can reorder the jets. Keep the original tagger p4 and daughter order.
    std::set<size_t> used;
    for (auto const& finalJet : finalJets) {
      auto const& daughters = finalJet.daughterPtrVector();
      size_t match = jets.size();
      for (size_t j = 0; j < jets.size(); ++j) {
        if (jets[j].daughterPtrVector() != daughters)
          continue;
        if (match != jets.size())
          throw cms::Exception("AK15Index") << "Ambiguous jet in " << e.id();
        match = j;
      }
      if (match == jets.size() || !used.insert(match).second)
        throw cms::Exception("AK15Index") << "Missing or repeated raw jet in " << e.id();
      auto const& jet = jets[match];
      px_.push_back(jet.px());
      py_.push_back(jet.py());
      pz_.push_back(jet.pz());
      energy_.push_back(jet.energy());
      counts_.push_back(daughters.size());
      for (auto const& ptr : daughters) {
        if (ptr.id() != pf.id() || ptr.key() >= pf->size())
          throw cms::Exception("AK15Index") << "Invalid packed PF reference in " << e.id();
        keys_.push_back(ptr.key());
      }
    }
    if (tree_->Fill() < 0)
      throw cms::Exception("AK15Index") << "Failed to write index";
  }

private:
  edm::EDGetTokenT<pat::JetCollection> raw_, final_;
  edm::EDGetTokenT<pat::PackedCandidateCollection> pf_;
  TTree* tree_;
  UInt_t run_, lumi_;
  ULong64_t event_;
  std::vector<unsigned int> counts_, keys_;
  std::vector<double> px_, py_, pz_, energy_;
};

DEFINE_FWK_MODULE(AK15IndexProducer);
