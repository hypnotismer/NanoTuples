#ifndef PhysicsTools_NanoTuples_MappedNano_hxx
#define PhysicsTools_NanoTuples_MappedNano_hxx

#include <ROOT/RDataFrame.hxx>
#include <ROOT/RDataSource.hxx>
#include <ROOT/RDF/RTreeColumnReader.hxx>
#include <TChain.h>
#include <TTreeReader.h>
#include <TFile.h>
#include <algorithm>
#include <map>
#include <memory>
#include <stdexcept>
#include <vector>

namespace NanoTuples {
struct InputTree {
   std::string path, tree, uuid;
   Long64_t size;
   InputTree(std::string p, std::string t, std::string id, Long64_t n)
      : path(std::move(p)), tree(std::move(t)), uuid(std::move(id)), size(n) {}
};

// One chain for standard columns and one for AK15 columns. Each RDF slot
// owns its readers, so implicit MT never shares a ROOT file cursor.
struct Cursor {
   TChain chain{"Events"};
   TTreeReader reader;
   Int_t previous = -1;
   explicit Cursor(const std::vector<InputTree>& files) {
      for (const auto& f : files)
         chain.AddFile(f.path.c_str(), f.size, f.tree.c_str());
      reader.SetTree(&chain);
   }
   void seek(Long64_t entry, const std::vector<InputTree>& files) {
      if (reader.SetEntry(entry) != TTreeReader::kEntryValid)
         throw std::runtime_error("Cannot read mapped Nano entry " + std::to_string(entry));
      const auto current = chain.GetTreeNumber();
      if (previous != current) {
         const auto& f = files.at(current);
         if (f.uuid != chain.GetFile()->GetUUID().AsString() || chain.GetTree()->GetEntries() != f.size)
            throw std::runtime_error("Mapped tree changed: " + f.path);
         previous = current;
      }
   }
};

struct Range {
   Range(ULong64_t e, Long64_t n, Long64_t a) : end(e), nano(n), ak15(a) {}
   ULong64_t end;
   Long64_t nano, ak15; // global chain offsets for the first entry in this interval
};

class MappedSource final : public ROOT::RDF::RDataSource {
   using Reader = ROOT::Detail::RDF::RColumnReaderBase;
   class CoverageReader final : public Reader {
      bool covered = true;
      void* GetImpl(Long64_t) override { return &covered; }
   };
   struct Slot {
      Cursor nano, ak15;
      size_t index = 0;
      Slot(const std::vector<InputTree>& n, const std::vector<InputTree>& a) : nano(n), ak15(a) {}
   };
   std::vector<InputTree> mainFiles, friendFiles;
   std::vector<Range> ranges;
   std::map<std::string,std::string> types;
   std::vector<std::string> names;
   std::vector<std::unique_ptr<Slot>> slots;
   bool scheduled = false;
   Record_t GetColumnReadersImpl(std::string_view, const std::type_info&) override { return {}; }
public:
   MappedSource(std::vector<InputTree> n, std::vector<InputTree> a, std::vector<Range> r,
                std::map<std::string,std::string> t) :
      mainFiles(std::move(n)), friendFiles(std::move(a)), ranges(std::move(r)), types(std::move(t)) {
      for (const auto& c : types) names.push_back(c.first);
   }
   const std::vector<std::string>& GetColumnNames() const override { return names; }
   bool HasColumn(std::string_view n) const override { return types.count(std::string(n)); }
   std::string GetTypeName(std::string_view n) const override { return types.at(std::string(n)); }
   void SetNSlots(unsigned int n) override {
      for (unsigned int i=0; i<n; ++i) slots.emplace_back(std::make_unique<Slot>(mainFiles, friendFiles));
   }
   void Initialize() override { scheduled = false; }
   void Finalize() override {
      for (auto& s : slots) { s->nano.reader.Restart(); s->ak15.reader.Restart(); }
   }
   std::vector<std::pair<ULong64_t,ULong64_t>> GetEntryRanges() override {
      std::vector<std::pair<ULong64_t,ULong64_t>> result;
      if (scheduled || ranges.empty()) return result;
      scheduled = true;
      const auto size = ranges.back().end;
      const auto step = std::max<ULong64_t>(1, (size + slots.size() - 1) / slots.size());
      for (ULong64_t i=0; i<size; i+=step) result.emplace_back(i, std::min(size, i+step));
      return result;
   }
   bool SetEntry(unsigned int slot, ULong64_t entry) override {
      auto& s = *slots.at(slot);
      auto& i = s.index;
      if (entry >= ranges[i].end || (i && entry < ranges[i-1].end))
         i = std::upper_bound(ranges.begin(), ranges.end(), entry,
               [](ULong64_t e, const Range& r){ return e < r.end; }) - ranges.begin();
      const auto offset = entry - (i ? ranges[i-1].end : 0);
      s.nano.seek(ranges[i].nano + offset, mainFiles);
      s.ak15.seek(ranges[i].ak15 + offset, friendFiles);
      return true;
   }
   std::unique_ptr<Reader> GetColumnReaders(unsigned int slot, std::string_view name,
                                            const std::type_info& type) override {
      if (name == "ak15.hasAK15Friend") return std::make_unique<CoverageReader>();
      const bool ak15 = name.substr(0,5) == "ak15.";
      auto& cursor = ak15 ? slots.at(slot)->ak15 : slots.at(slot)->nano;
      const std::string branch(ak15 ? name.substr(5) : name);
      using namespace ROOT::Internal::RDF;
#define NANO_READER(T) if (type == typeid(T)) return std::make_unique<RTreeColumnReader<T>>(cursor.reader, branch);
#define NANO_TYPES(T) NANO_READER(T) NANO_READER(ROOT::VecOps::RVec<T>)
      NANO_TYPES(bool) NANO_TYPES(char) NANO_TYPES(signed char) NANO_TYPES(unsigned char)
      NANO_TYPES(short) NANO_TYPES(unsigned short) NANO_TYPES(int) NANO_TYPES(unsigned int)
      NANO_TYPES(long) NANO_TYPES(unsigned long) NANO_TYPES(Long64_t) NANO_TYPES(ULong64_t)
      NANO_TYPES(float) NANO_TYPES(double)
#undef NANO_TYPES
#undef NANO_READER
      throw std::runtime_error("Unsupported mapped Nano column type for " + branch);
   }
};

inline ROOT::RDataFrame MakeMappedFrame(const std::vector<InputTree>& n, const std::vector<InputTree>& a,
                                       const std::vector<Range>& r, const std::map<std::string,std::string>& t) {
   return ROOT::RDataFrame(std::make_unique<MappedSource>(n,a,r,t));
}
}
#endif
