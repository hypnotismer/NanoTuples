# 2024 MiniAOD submission

Create each sample by hand under `samples/<datasetname>/<prepid>/`. Put its input path in a file named `dataset`. For central samples, that path is the full DAS dataset; `request_run.py` queries `prod/global`. For signal, put the XRootD directory containing its MiniAOD ROOT files in `dataset`.

```bash
cd "$CMSSW_BASE/src/PhysicsTools/NanoTuples"
mkdir -p samples/TTto2L2Nu_TuneCP5_13p6TeV_powheg-pythia8/GEN-RunIII2024Summer24MiniAODv6-00002
printf '%s\n' '/TTto2L2Nu_TuneCP5_13p6TeV_powheg-pythia8/RunIII2024Summer24MiniAODv6-150X_mcRun3_2024_realistic_v2-v3/MINIAODSIM' > samples/TTto2L2Nu_TuneCP5_13p6TeV_powheg-pythia8/GEN-RunIII2024Summer24MiniAODv6-00002/dataset
```

The signal `dataset` file can instead contain a full XRootD directory URL, for example `root://cceos.ihep.ac.cn:1094//store/user/zkou/MiniAODstore/V0/2024/MC/WZR_012j_NLO_WToLNu_ZRTo3Glu_M-100_13p6TeV-pythia8`. The sample name and prep id come from the two directories under `samples/`, not from the XRootD path. `PrivateMiniAOD-V0-2024` is a local label for this example, not an McM prep id. A central `MINIAOD` dataset is data; other datasets are MC.

From `submit/`, pass the two directory names to the generator. These examples put one file in each JDL; remove `--max-files 1` to queue the full sample:

```bash
cd "$CMSSW_BASE/src/PhysicsTools/NanoTuples/submit"
./x509up-gen
# Signal
python3 request_run.py WZR_012j_NLO_WToLNu_ZRTo3Glu_M-100_13p6TeV-pythia8 PrivateMiniAOD-V0-2024 --max-files 1
# Background MC
python3 request_run.py TTto2L2Nu_TuneCP5_13p6TeV_powheg-pythia8 GEN-RunIII2024Summer24MiniAODv6-00002 --max-files 1
# 2024 data
python3 request_run.py JetMET0 Run2024C-MINIv6NANOv15-v1 --max-files 1
```

For 2024 data, `samples/` contains the `MINIv6NANOv15` C-I datasets for JetMET0/1, EGamma0/1, and Muon0/1. Review a generated JDL under `submit/jdl/` and submit it with `condor_submit jdl/<datasetname>_<prepid>.jdl`.

Use `request_run_slim.py` with the same two names for slim output. `--nolog` gives every file the Run 2 `overwritten` log names; the default keeps separate logs. `--events` and `--max-files` are optional. The JDL uses 8 CPUs and 4096 MB of memory, as in Run 2. The runtime limit is four hours.

Use `request_run_friend.py` with the same two directory names for a checked AK15 friend with full payload for unmatched events:

```bash
python3 request_run_friend.py JetMET0 Run2024C-MINIv6NANOv15-v1 --max-files 1
```

For a deterministic roughly one-tenth subset, use the friend entry with `--one-in 10`. To write it into the separate `submit/jdl_0p1/` directory:

```bash
python3 request_run_friend.py EGamma0 Run2024C-MINIv6NANOv15-v1 --one-in 10 --jdl-dir jdl_0p1
python3 request_run_friend.py TTto2L2Nu_TuneCP5_13p6TeV_powheg-pythia8 GEN-RunIII2024Summer24MiniAODv6-00002 --one-in 10 --jdl-dir jdl_0p1
```

For data, this keeps complete lumisections with `luminosityBlock % 10 == 0`, consistently across primary datasets and runs. DBS block lumi metadata identifies every file containing a selected lumi, including lumis split across files; files without selected events are omitted. The sum of per-lumi event counts must agree with the cached full-file count. The JDL embeds each file's lumi ranges and selected event count, so no external selection JSON or worker DBS lumi query is needed. The worker applies `PoolSource.lumisToProcess` before reconstruction, reads the selected lumis without an event limit, and checks the resulting event count before publishing the friend. Input/authentication errors remain fatal. The filtered ROOT `LuminosityBlocks` trees record the selected lumis; downstream luminosity calculation should use their union and the usual certified-lumi mask. The resulting integrated luminosity is not assumed to be exactly one tenth. Data job count can remain much larger than one tenth because a MiniAOD file usually spans several lumis.

For MC, input LFNs are sorted and files at zero-based indices `0, 10, 20, ...` are retained in full. Their original `Runs.genEventSumw` remains suitable for normalization. `--events` is disallowed with `--one-in`; `--max-files`, if supplied, limits the already selected file list. Partial output goes to `CustomizedNanoAOD-friend-1of10/V0/2024/...`, with logs under `friend-1of10/`, so it cannot overwrite full-sample friend output. Without `--jdl-dir`, this option defaults to `submit/jdl_1of10/`. Full and slim submission behavior is unchanged.

The three submission entry points are separate: `request_run.py` prepares full customized NanoAOD, `request_run_slim.py` prepares slim output, and `request_run_friend.py` prepares checked friend output. They share input scanning, event counting and JDL writing helpers. There is no `--output-kind` switch. Official Nano discovery and friend-specific JDL configuration live in `request_run_friend.py`.

Before writing a friend JDL, `request_run_friend.py` obtains the associated official standard NanoAODv15 production series from global DBS, including shared AOD-parent productions. It queries only registered versions of that standard series and tries them in descending numeric version order. Specialised Nano series and independent event samples are outside this query.

For each version it checks `VALID` status, association with the input MiniAOD, and the valid file count. An unavailable or incompatible version produces a warning and the next older registered version is checked. The final output prints the full selected dataset, version, file count and event count, with an explicit fallback warning when an older version is used. Generation fails only when no usable candidate remains, when the production series is ambiguous, or when DBS itself cannot be queried reliably. `--official-dataset` can identify a production series; all registered versions in that series are still tried newest first.

Friend jobs use `run-mc-2024-friend.sh` or `run-data-2024-friend.sh`, write a JDL with a `_friend` suffix, and put logs in the sample's `friend/` log directory. ROOT files go under `CustomizedNanoAOD-friend/V0/2024/...`; the default full and existing slim paths are unchanged.

The friend worker first produces the same full customized NanoAOD, then runs `python/partition_friend_nano.py` **before deleting the full file**. It discovers valid files in the exact official dataset passed by the JDL and compares every `(run, luminosityBlock, event)` with integer precision. The output ROOT file contains:

- `Events`: only events found exactly once in official Nano, with event IDs and all configured AK15 reco/gen collections, counters and tagger outputs. Standard Nano branches are omitted here.
- `MissingEvents`: only events absent from official Nano, retaining **every Events branch** from the full customized Nano, including standard variables and both AK15 tagger outputs. This tree is omitted when every event is covered.
- `NanoTuplesFriendCheck`: the format identifier, exact official datasets and file URLs, consulted file UUIDs, matched entry intervals, input provenance, checked counts and missing lumi counts. `Runs`, `LuminosityBlocks` and `tag` retain the original input metadata; `MetaData` and `ParameterSets` are omitted.

`Events.GetEntries() + MissingEvents.GetEntries()` equals the original event count; no event is dropped. A single TTree cannot remove branches only for selected rows, hence the two trees. Zero-AK15 events are retained. Ambiguous/duplicate event IDs and DAS or file-read failures abort without publishing a reduced output. The input full Nano is deleted by the worker only after output validation succeeds. An AK15-only file from an older production cannot reconstruct missing standard branches.

To run the checked partitioner by hand in a CMSSW environment:

```bash
python3 python/partition_friend_nano.py nano.root nano_friend.root \
  --miniaod /store/data/.../MINIAOD/.../mini.root \
  --official-dataset /EGamma0/Run2024C-MINIv6NANOv15-v1/NANOAOD \
  --scratch /tmp/zkou
```

`python/friend_nano.py` remains available for legacy all-event AK15-only extraction. It does not perform official-Nano matching or preserve full-payload fallback. New friend production uses the checked partitioner above. Existing old JDLs must be regenerated to pass `NANO_OFFICIAL_DATASETS` to the checked worker.

Friend production still needs temporary disk space for the full NanoAOD. Keep the production configuration, repository revision, model versions, and MiniAOD file list alongside the production records. WZR signal without official Nano should continue to use full or slim output.

### Friend output metadata

The worker matches the three event identifiers once and writes `NanoTuplesFriendCheck` as a JSON-encoded `TObjString` inside each ROOT output. Its format remains `NanoTuples-mapped-friend-v2`. `official_files` records each official file's `uri`, `uuid`, total `events`, `matched_events` and half-open entry `ranges` (`[start, stop)`). The matched rows in `Events` follow the order of `official_files` and their ranges. Unmatched rows retain their complete payload in `MissingEvents`.

Each ROOT output also records its source MiniAOD, total/matched/missing counts and missing lumi counts. The mapping refers to the official files available during production. The source `Runs`, `LuminosityBlocks` and `tag` are preserved for the complete input, including matched and missing events.

The submission generator writes only a JDL, including for friend mode. There is no external friend JSON manifest, connection/finalization step, or analysis loader in this repository.

When `samples/<datasetname>/<prepid>/filelist` exists, the generator reuses it. Otherwise it queries DAS or lists the signal XRootD directory and writes `filelist` in the same format as Run 2. It writes one JDL per sample under `submit/jdl/` and logs under `submit/log/<datasetname>/<prepid>/`; it does not submit automatically. The proxy comes from `submit/x509up-gen` and is referenced in the JDL as `submit/x509up`.

The default custom taggers are the original **AK15 GloParTv2** (`GlobalParticleTransformerV2-AK15`) and **AK15 Xggg finetune** (`GlobalParticleTransformerV2-AK15-Finetuned-Xggg`). They use separate radius-1.5 tag infos, preprocessing and ONNX models from `ak15/V02/` and `ak15/V02_xggg_finetune/`. Output branches start with `AK15Puppi_globalParT2_` and `AK15Puppi_inclParTMDV2_xggg_`. Additional custom AK8 taggers are disabled; standard Nano AK8 content is still produced.

The worker creates CMSSW_15_0_10, clones the latest `hypnotismer/NanoTuples` branch `nanov15-finetune-xggg`, logs the actual revision, downloads the two AK15 models, builds, runs, and copies the output to IHEP EOS. Before building, it copies only the `Utilities/XrdAdaptor` library/plugin sources and build files from the installed release and applies `patches/xrdadaptor-pointer-safety.patch`, the official [15_0_X backport #51162](https://github.com/cms-sw/cmssw/pull/51162) of [#49704](https://github.com/cms-sw/cmssw/pull/49704). This prevents a segmentation fault when XRootD transport information is absent during error reporting. The patched library is compiled in the job area; AK15 and friend processing are unchanged. Genuine input-read failures still abort the job without publishing a reduced output. Jobs do not pin a commit. Commit and push every completed code change to that GitHub branch before submitting or releasing production jobs.

## Sample scans

A sample directory needs `dataset` and, after scanning, `filelist`. The submission generator reads an existing `filelist` or scans the path in `dataset` and saves one. Central DAS queries use `prod/global`; when DAS does not provide a file's event count, the generator reads the ROOT `Events` tree. Signal XRootD paths use `xrdfs` to list files and read each ROOT `Events` tree. During ROOT counting it prints each file path and its event count. A JDL is written only after every input file has an event count.

To prefill missing file lists for all samples, run `python3 python/scan_datasets.py --workers 4` from the NanoTuples checkout. `--only <datasetname>` limits it to one sample name, and `--force` refreshes an existing `filelist`. This command does not create JDLs or submit jobs. The older `expected_summary.json`, `scan.json`, and `dbs_instance` files are no longer used.
