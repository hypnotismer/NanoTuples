#ifndef PhysicsTools_NanoTuples_FriendEventKeys_h
#define PhysicsTools_NanoTuples_FriendEventKeys_h

#include "DataFormats/Provenance/interface/EventAuxiliary.h"
#include "TTreeReader.h"
#include "TTreeReaderValue.h"

#include <stdexcept>
#include <vector>

namespace nanoTuplesFriend {
  template <class T>
  const T& read(TTreeReaderValue<T>& branch) {
    const T* value = branch.Get();
    if (!value || !branch.IsValid())
      throw std::runtime_error("Cannot read event identifier branch");
    return *value;
  }

  // The position of each triple is its physical Events entry, also for duplicates.
  inline std::vector<ULong64_t> eventKeys(TTree& tree, bool mini) {
    TTreeReader reader(&tree);
    std::vector<ULong64_t> keys;
    keys.reserve(3 * tree.GetEntries());
    if (mini) {
      TTreeReaderValue<edm::EventAuxiliary> auxiliary(reader, "EventAuxiliary");
      while (reader.Next()) {
        const auto& aux = read(auxiliary);
        keys.insert(keys.end(), {aux.run(), aux.luminosityBlock(), aux.event()});
      }
    } else {
      TTreeReaderValue<UInt_t> run(reader, "run"), lumi(reader, "luminosityBlock");
      TTreeReaderValue<ULong64_t> event(reader, "event");
      while (reader.Next())
        keys.insert(keys.end(), {read(run), read(lumi), read(event)});
    }
    if (reader.GetEntryStatus() != TTreeReader::kEntryBeyondEnd ||
        keys.size() != 3 * static_cast<std::size_t>(tree.GetEntries()))
      throw std::runtime_error("Incomplete Events identifier scan");
    return keys;
  }
}

#endif
