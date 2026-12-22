#include <map>
#include <numeric>

#include "DataFormats/PatCandidates/interface/Jet.h"
#include "DataFormats/PatCandidates/interface/PackedCandidate.h"
#include "FWCore/Framework/interface/Event.h"
#include "FWCore/Framework/interface/MakerMacros.h"
#include "FWCore/Framework/interface/one/EDFilter.h"
#include "FWCore/ParameterSet/interface/ParameterSet.h"
#include "PhysicsTools/NanoTuples/interface/FriendEventKeys.h"
#include "TFile.h"

// The PoolSource can visit events in a different order than either ROOT file.
// Validate the physical addresses once, then dispatch by verified event ID.
class AK15JetRestorer : public edm::one::EDFilter<> {
  struct Row {
    unsigned int slot;
    std::vector<unsigned int> sizes, keys;
    std::vector<reco::Candidate::LorentzVector> p4;
  };
  std::map<edm::EventID, Row> rows_;
  edm::EDGetTokenT<pat::PackedCandidateCollection> pf_;

  void load(TFile& file, const char* name, unsigned int count, const std::vector<ULong64_t>& raw) {
    auto tree = file.Get<TTree>(name);
    if (!tree || tree->GetEntries() != count)
      throw cms::Exception("AK15Index") << "Missing or truncated " << name;
    TTreeReader reader(tree);
    TTreeReaderValue<UInt_t> run(reader, "run"), lumi(reader, "luminosityBlock");
    TTreeReaderValue<ULong64_t> event(reader, "event");
    TTreeReaderValue<Long64_t> entry(reader, "miniEntry");
    TTreeReaderValue<std::vector<unsigned int>> sizes(reader, "AK15Puppi_nConstituents"),
        keys(reader, "AK15Puppi_constituentIdx");
    TTreeReaderValue<std::vector<double>> px(reader, "AK15Puppi_rawPx"), py(reader, "AK15Puppi_rawPy"),
        pz(reader, "AK15Puppi_rawPz"), energy(reader, "AK15Puppi_rawE");
    using nanoTuplesFriend::read;
    const auto offset = rows_.size();
    while (reader.Next()) {
      edm::EventID id(read(run), read(lumi), read(event));
      const auto i = read(entry);
      if (i < 0 || static_cast<size_t>(i) >= raw.size() / 3 || raw[3 * i] != id.run() ||
          raw[3 * i + 1] != id.luminosityBlock() || raw[3 * i + 2] != id.event())
        throw cms::Exception("AK15Index") << "Mini entry mismatch for " << id;
      Row row{static_cast<unsigned int>(rows_.size()), read(sizes), read(keys), {}};
      const auto n = row.sizes.size();
      if (read(px).size() != n || read(py).size() != n || read(pz).size() != n || read(energy).size() != n ||
          std::accumulate(row.sizes.begin(), row.sizes.end(), size_t{0}) != row.keys.size())
        throw cms::Exception("AK15Index") << "Inconsistent jet or daughter count in " << id;
      for (size_t j = 0; j < n; ++j)
        row.p4.emplace_back((*px)[j], (*py)[j], (*pz)[j], (*energy)[j]);
      if (!rows_.emplace(id, std::move(row)).second)
        throw cms::Exception("AK15Index") << "Duplicate index key " << id;
    }
    if (reader.GetEntryStatus() != TTreeReader::kEntryBeyondEnd || rows_.size() != offset + count)
      throw cms::Exception("AK15Index") << "Failed to read " << name;
  }

public:
  explicit AK15JetRestorer(edm::ParameterSet const& cfg)
      : pf_(mayConsume<pat::PackedCandidateCollection>(cfg.getParameter<edm::InputTag>("candidates"))) {
    produces<pat::JetCollection>();
    produces<unsigned int>("row");
    TDirectory::TContext context;
    std::unique_ptr<TFile> mini(TFile::Open(cfg.getParameter<std::string>("mini").c_str()));
    if (!mini || mini->IsZombie() || mini->TestBit(TFile::kRecovered) ||
        cfg.getParameter<std::string>("uuid") != mini->GetUUID().AsString())
      throw cms::Exception("AK15Index") << "Cannot verify source MiniAOD UUID";
    auto tree = mini->Get<TTree>("Events");
    if (!tree || tree->GetEntries() != cfg.getParameter<long long>("miniEvents"))
      throw cms::Exception("AK15Index") << "MiniAOD count mismatch";
    tree->AddBranchToCache("EventAuxiliary", true);
    tree->StopCacheLearningPhase();
    const auto raw = nanoTuplesFriend::eventKeys(*tree, true);
    std::unique_ptr<TFile> file(TFile::Open(cfg.getParameter<std::string>("index").c_str()));
    if (!file || file->IsZombie() || file->TestBit(TFile::kRecovered))
      throw cms::Exception("AK15Index") << "Cannot read indexed friend";
    load(*file, "AK15Index", cfg.getParameter<unsigned int>("events"), raw);
    auto missing = cfg.getParameter<unsigned int>("missing");
    if (missing)
      load(*file, "AK15MissingIndex", missing, raw);
  }

  bool filter(edm::Event& e, edm::EventSetup const&) override {
    auto it = rows_.find(e.id());
    if (it == rows_.end())
      return false;  // rejected MC, selected lumis or a partial production
    auto const& row = it->second;
    auto pf = e.getHandle(pf_);
    auto jets = std::make_unique<pat::JetCollection>();
    size_t position = 0;
    for (size_t j = 0; j < row.p4.size(); ++j) {
      auto& jet = jets->emplace_back();
      jet.setP4(row.p4[j]);
      for (unsigned int i = 0; i < row.sizes[j]; ++i) {
        auto key = row.keys[position++];
        if (key >= pf->size())
          throw cms::Exception("AK15Index") << "Packed candidate out of range in " << e.id();
        jet.addDaughter(reco::CandidatePtr(edm::Ptr<pat::PackedCandidate>(pf, key)));
      }
    }
    e.put(std::make_unique<unsigned int>(row.slot), "row");
    e.put(std::move(jets));
    return true;
  }
};

DEFINE_FWK_MODULE(AK15JetRestorer);
