# NanoTuples

Custom NanoAOD ntuple producers with additional boosted jet taggers and their PF candidates.

This branch provides a recipe for integrating a self-trained tagger into the MiniAODv6-NanoAODv15 workflow.

The code is compatible with CMSSW_15_0_X.

<!-- TOC -->

- [NanoTuples](#nanotuples)
    - [Version](#version)
    - [Setup](#setup)
        - [Set up CMSSW](#set-up-cmssw)
        - [Get customized NanoAOD producers](#get-customized-nanoaod-producers)
        - [Download the models](#download-the-models)
        - [Compile](#compile)
        - [Test](#test)
        - [Model configuration (optional)](#model-configuration-optional)
        - [Adding new models (optional)](#adding-new-models-optional)
    - [Production](#production)

<!-- /TOC -->

------

## Version

The current version is based on [NanoAODv15](https://gitlab.cern.ch/cms-nanoAOD/nanoaod-doc/-/wikis/Releases/NanoAODv15).

------

## Setup

### Set up CMSSW

```bash
cmsrel CMSSW_15_0_10
cd CMSSW_15_0_10/src
cmsenv
```

### Get customized NanoAOD producers

```bash
git clone https://github.com/colizz/NanoTuples.git PhysicsTools/NanoTuples -b release/nanov15
```

### Download the models

```bash
# Model paths to download
models=(
    "InclParticleTransformer-MD/ak8/V01/model.onnx"                     # GloParT v1
    "InclParticleTransformer-MD/ak8/V02-HidLayer/model_embed.onnx"      # GloParT v2 (exposing hidden-layer)
    "InclParticleTransformer-MD/ak8/V03/model.onnx"                     # GloParT v3 (the cmssw version)
    "InclParticleTransformer-MD/ak8/V03FullScore/model_full_score.onnx" # GloParT v3 (the full-score version, w/ hidden layer)
    "InclParticleTransformer-MD/ak15/V02/model.onnx"                    # GloParT v2 for AK15 jets
)

for path in "${models[@]}"; do
  wget "https://coli.web.cern.ch/coli/repo/NanoTuples_data/$path" -O "$CMSSW_BASE/src/PhysicsTools/NanoTuples/data/$path" --quiet --show-progress
done
```

### Xggg fine-tuned AK15 tagger

On branch `nanov15-finetune-xggg`, the 2024 data and MC customizations enable the AK15 xggg tagger by default. Its six `AK15Puppi_inclParTMDV2_xggg_*` branches are `probXggg`, `probLeak`, `probTop`, `probQCD`, `resonanceMassCorr`, and `visiableMassCorr` (legacy spelling).

MC production also saves `AK15Puppi_genJetAK15Idx` as an `int16` index into
`GenJetAK15`, following the standard AK8 convention. Unmatched jets and matches
outside the gen table's `pt > 100 GeV` selection receive `-1`. Data has no such
branch. The index preserves the PAT association; downstream JER still checks
its distance and pt compatibility before using it.

The original CMSSW_10_6_31 preprocessing files are kept under `data/InclParticleTransformer-MD/ak15/V02_xggg_finetune/`. The Run 2 ONNX file is not included. Before running `cmsRun`, place a validated Run 3 model at `model.onnx` in that directory and confirm that its inputs and outputs match `preprocess_corr.json` and the tagger cff. The standard AK8 model configured by this branch must also be installed using the download recipe above.

The test MiniAOD files are documented in `/afs/cern.ch/user/z/zkou/eos/xggg/test/miniAOD_2024/samples.json`. For a W+jets test, replace `--filein` in the MC test command below with `file:/afs/cern.ch/user/z/zkou/eos/xggg/test/miniAOD_2024/mc/WJets_2024.root`.

### Compile

```bash
scram b -j8
```

### Test

Test commands

MC (Summer24, MiniAODv6):

```bash
cmsDriver.py  --python_filename test_nanoTuples_mc2024.py --eventcontent NANOAODSIM --customise PhysicsTools/NanoTuples/nanoTuples_cff.nanoTuples_customizeMC --datatier NANOAODSIM --fileout file:nano_mc2024.root --conditions 150X_mcRun3_2024_realistic_v2 --step NANO --scenario pp --filein /store/mc/RunIII2024Summer24MiniAODv6/QCD_Bin-PT-800to1000_TuneCP5_13p6TeV_pythia8/MINIAODSIM/150X_mcRun3_2024_realistic_v2-v2/120000/1b7182ab-2d1d-4c1f-96bf-930e464d0ac7.root --era Run3_2024 --mc -n 10
```

Data (Summer24, MiniAODv6):

```bash
cmsDriver.py --python_filename test_nanoTuples_data2024.py --eventcontent NANOAOD --customise PhysicsTools/NanoTuples/nanoTuples_cff.nanoTuples_customizeData --datatier NANOAOD --fileout file:nano_data2024.root --conditions 150X_dataRun3_v2 --step NANO --scenario pp --filein /store/data/Run2024C/JetMET1/MINIAOD/MINIv6NANOv15-v1/2530000/f91e593e-2d71-4e88-91cb-116eb66cb80d.root --era Run3_2024 --data -n 10
```

### 2024 AK15 friend production

Run `python3 request_run_friend.py <sample> <prepid>` from `submit/`. Each job
processes one MiniAOD. The friend path runs AK15 reclustering, substructure,
the two AK15 taggers and optional index capture. It skips the standard
Nano sequence and retains the run and lumi metadata, including MC weight
sums before matching. Full and slim production keep the standard sequence.
Private WZR samples use full production.

For MC, the job reads the entire original Mini's
`EventAuxiliary`, even with `--events`. It keeps an AK15 row when its
`(run, luminosityBlock, event)` occurs once in the source Mini and once across
the candidate Nano files in the selected official dataset version.

For MC, `request_run_friend.py` prepares the DBS file relationships and
lumi comparisons once per official dataset when it writes the JDL. Each
queue row carries a compressed `NANO_MC_PLAN` environment variable with the
candidate Nano files and the Mini sources that may still need checking.
The job arguments and ROOT format are unchanged. This uses live DBS metadata
and requires no prior event scan, sidecar file or post-production step.

* A Nano with file parents must list the input Mini, and every parent must
  be a MiniAODSIM file. Conflicting relations cannot trigger a fallback.
* Only Nano files without file parents use the dataset parent and lumi
  fallback. Their lumi counts may be absent or all-zero placeholders.
  Other counts must agree with the file total. Unusable lists leave the Nano
  in the candidate set. The worker narrows the candidates again for filtered
  inputs and counts duplicate keys across both kinds of Nano.
* A direct match considers its own co-parents. A fallback match considers
  the entire registered Mini source pool, including unsubmitted and invalid
  files even for `--one-in` and `--max-files`. Only disjoint lumi lists
  with counts accounting for all Mini entries can exclude another source.
  For overlapping or incomplete lists the worker checks the original event
  IDs in other valid Minis as needed.

Workers check the dataset summaries, the source and selected Nano file
identities, and the actual source run/lumi set. A mismatch triggers fresh
DBS matching. Old MC JDLs, incomplete source lumi lists and unusually large
plans also use live matching. Regenerate JDLs after catalogue corrections
that leave the summaries and file identities unchanged. A failed DBS request
or required valid file read fails the job. Duplicate, missing and unresolved
matches drop the affected MC rows.

The ROOT object `NanoTuplesFriendCheck` records the official file UUIDs and
half-open entry ranges in friend row order. For MC, `friend_events` plus
`dropped_events` equals the number of customized rows in `events`.
`dropped_by_reason` gives the counts and `Runs` retains the input normalization.
`matching_scope` describes the Nano candidates read by the job
(`direct_file_parents`, `dataset_parent_lumis` or `mixed`).
`nano_files_without_parents` counts missing relations in the dataset and
`fallback_nano_candidates` counts the files left after lumi filtering.
`other_parent_files` counts other possible Mini sources before lumi exclusion.

For data, the worker first matches the selected AK15 rows to official Nano.
If any rows are missing, the same job runs the full customized Nano config
on only those events and writes them to `MissingEvents`. It verifies the
event IDs and aligns the second capture to those rows. If all rows are
missing it reuses the original lumi selection and event limit. Official
file read errors, ambiguous matches and failed recovery fail the job.
The worker publishes one ROOT file after validation.

### Optional AK15 constituent index and retagging

To enable later inference on the same AK15 jets, run these commands from `submit/`.

```bash
python3 request_run_friend.py EGamma0 Run2024C-MINIv6NANOv15-v1 --save-ak15-index
condor_submit jdl/EGamma0_Run2024C-MINIv6NANOv15-v1_friend_index.jdl
```

The option writes one ROOT file per input Mini under
`CustomizedNanoAOD-friend-index/V0/2024/{Data,MC}/<sample>/<prepid>/`.
The default friend, full and slim outputs stay separate. Older friends
lack the original constituent assignments and need regeneration for retagging.

* The temporary capture runs alongside the existing AK15 path. The job
  checks the original packed candidate references and maps jets to final
  AK15Puppi order before writing. The event identifiers align independently
  scheduled streams. MC reuses its source check. Data reads the original
  Mini EventAuxiliary to recover physical entries.
* `AK15Index[i]` corresponds to `Events[i]`. For unmatched data,
  `AK15MissingIndex[i]` corresponds to `MissingEvents[i]`. Rejected MC
  rows have no index. Within each row, split `AK15Puppi_constituentIdx`
  using the per-jet lengths in `AK15Puppi_nConstituents`. These ordered
  keys index the original Mini's `packedPFCandidates` at `miniEntry`.
  The double-precision `AK15Puppi_rawPx`, `rawPy`, `rawPz` and `rawE`
  columns preserve the tagger jet momentum. All four use the AK15Puppi prefix.
* `NanoTuplesFriendCheck` contains the source LFN, `raw_mini_uuid`,
  `raw_mini_events` and `ak15_index_version`. The retag worker checks
  the Mini UUID, physical entries, event IDs, jet counts and indices.
  An input or validation error fails the job before stage-out.

For a full Nano, including private WZR signal, use
`python3 request_run.py <sample> <prepid> --save-ak15-index`. This keeps the
usual full output path and every Nano branch. It adds the aligned
`AK15Index` tree and `NanoTuplesAK15Index` metadata including the original
Mini URL, UUID, event count and sample type. No official Nano is needed.
The same retag command accepts this full file. Keep the source Mini available.

Once indexed friends exist, use one sample directory or a single ROOT file.
Directory listings are non-recursive. Standard Data/MC paths select the
worker automatically. Elsewhere, specify `--mode data` or `--mode mc`.

```bash
base=root://cceos.ihep.ac.cn:1094//store/user/zkou/CustomizedNanoAOD-friend-index/V0/2024
python3 request_run_retag.py --input "$base/Data/EGamma0/Run2024C-MINIv6NANOv15-v1" --tagger Xggg
condor_submit jdl_retag/EGamma0_Run2024C-MINIv6NANOv15-v1_Xggg_retag.jdl
```

Each job reads one friend and its original Mini. It restores the saved jets,
recomputes the inputs using packed candidates, lost tracks, primary and
secondary vertices, and runs only the requested model. No official Nano
lookup or clustering is needed. The output keeps the basename under
`CustomizedNanoAOD-retag/<tagger>/V0/2024/{Data,MC}/<sample>/<prepid>/`.
Use a distinct `--output root://.../base` for different input productions
with the same filenames. Output trees preserve the corresponding friend
row and jet order and contain identifiers, `nAK15Puppi` and
`AK15Puppi_<tagger>_<score>`. `NanoTuplesRetag` records the model name,
parent friend UUID and original Mini identity.

With the model installed, run this local test in the built CMSSW environment.

```bash
cmsRun retag_cfg.py friend=/path/to/indexed.root tagger=Xggg output=scores.root
```

Use `mini=/path/to/replica.root` to read a local copy of the same Mini.
The registered models are `Xggg` and `GloParTv2`. Retagging saves all
declared raw model outputs. For another compatible tagger, register its
module, producer prefix, model directory and download URL in
`python/newTagger/ak15_models.py`. The module must expose matching
`<prefix>TagInfos` and `<prefix>JetTags` configurations. This format
preserves the existing jet membership and four-vectors. Models requiring
different clustering or additional PAT jet information need other inputs.

### Model configuration (optional)

To configure which models are run and which outputs are saved in NanoAOD, edit `python/nanoTuples_cff.py`:
- Add new models to the `customAK8Taggers` and (if `addAK15=True`) `customAK15Taggers` lists.
- Use `keepBranchMap` to specify which model output scores should be stored in the NanoAOD files.

### Adding new models (optional)

- Place your model directory (containing the ONNX and JSON files) under `data/`. The directory should include:
  - The model file in `.onnx` format.
  - A pre-processing JSON file, which is required by CMSSW's `boostedJetONNXJetTagsProducer` module to correctly run the model inference.
- Add the model's cff file in `python/newTagger/`, which defines the inference module:  
  - Includes **"TagInfos"** (to acquire input variables for inference) and **"JetTags"** (the inference module).  
- Integrate the **"TagInfos"** and **"JetTags"** modules for the new model into `python/newTagger/jetTools.py` and `python/newTagger/bTaggingCustomUtils.py`.  
- Modify `python/nanoTuples_cff.py` to enable the additional tagger inference using the **"updateJetCollection"** utility and specify the scores to store in NanoAOD.

<!--
------

## Production

**Step 0**: switch to the crab production directory and set up grid proxy, CRAB environment, etc.

```bash
cd $CMSSW_BASE/src/PhysicsTools/NanoTuples/crab
# set up grid proxy
voms-proxy-init -rfc -voms cms --valid 168:00
# set up CRAB env (must be done after cmsenv)
source /cvmfs/cms.cern.ch/common/crab-setup.sh
```

**Step 1**: generate the python config file with `cmsDriver.py` with the following commands:


MC (UL16, Run B-F, pre-VFP/APV, MiniAODv1):

```bash
cmsDriver.py mc2016 -n -1 --mc --eventcontent NANOAODSIM --datatier NANOAODSIM --conditions 106X_mcRun2_asymptotic_preVFP_v9 --step NANO --nThreads 1 --era Run2_2016,run2_nanoAOD_106Xv1 --customise PhysicsTools/NanoTuples/nanoTuples_cff.nanoTuples_customizeMC --filein file:step-1.root --fileout file:nano.root --no_exec
```

MC (UL16, Run G-H, post-VFP, MiniAODv1):

```bash
cmsDriver.py mc2016 -n -1 --mc --eventcontent NANOAODSIM --datatier NANOAODSIM --conditions 106X_mcRun2_asymptotic_v15 --step NANO --nThreads 1 --era Run2_2016,run2_nanoAOD_106Xv1 --customise PhysicsTools/NanoTuples/nanoTuples_cff.nanoTuples_customizeMC --filein file:step-1.root --fileout file:nano.root --no_exec
```

Data (UL16, MiniAODv1):

```bash
cmsDriver.py data2016 -n -1 --data --eventcontent NANOAOD --datatier NANOAOD --conditions 106X_dataRun2_v32 --step NANO --nThreads 1 --era Run2_2016,run2_nanoAOD_106Xv1 --customise PhysicsTools/NanoTuples/nanoTuples_cff.nanoTuples_customizeData --filein file:step-1.root --fileout file:nano.root --no_exec
```


MC (UL17, MiniAODv1):

```bash
cmsDriver.py mc2017 -n -1 --mc --eventcontent NANOAODSIM --datatier NANOAODSIM --conditions 106X_mc2017_realistic_v8 --step NANO --nThreads 1 --era Run2_2017,run2_nanoAOD_106Xv1 --customise PhysicsTools/NanoTuples/nanoTuples_cff.nanoTuples_customizeMC --filein file:step-1.root --fileout file:nano.root --no_exec
```

Data (UL17, MiniAODv1):

```bash
cmsDriver.py data2017 -n -1 --data --eventcontent NANOAOD --datatier NANOAOD --conditions 106X_dataRun2_v32 --step NANO --nThreads 1 --era Run2_2017,run2_nanoAOD_106Xv1 --customise PhysicsTools/NanoTuples/nanoTuples_cff.nanoTuples_customizeData --filein file:step-1.root --fileout file:nano.root --no_exec
```

MC (UL18, MiniAODv1):

```bash
cmsDriver.py mc2018 -n -1 --mc --eventcontent NANOAODSIM --datatier NANOAODSIM --conditions 106X_upgrade2018_realistic_v15_L1v1 --step NANO --nThreads 1 --era Run2_2018,run2_nanoAOD_106Xv1 --customise PhysicsTools/NanoTuples/nanoTuples_cff.nanoTuples_customizeMC --filein file:step-1.root --fileout file:nano.root --no_exec
```

Data (UL18, MiniAODv1):

```bash
cmsDriver.py data2018abc -n -1 --data --eventcontent NANOAOD --datatier NANOAOD --conditions 106X_dataRun2_v32 --step NANO --nThreads 1 --era Run2_2018,run2_nanoAOD_106Xv1 --customise PhysicsTools/NanoTuples/nanoTuples_cff.nanoTuples_customizeData --filein file:step-1.root --fileout file:nano.root --no_exec
```


**Step 2**: use the `crab.py` script to submit the CRAB jobs:

For MC:

`python crab.py -p mc_NANO.py --site T2_CH_CERN -o /store/user/$USER/outputdir -t NanoTuples-[version] -i mc.txt --num-cores 1 --send-external -s FileBased -n 2 --work-area crab_projects_mc --dryrun`

For data:

`python crab.py -p data_NANO.py --site T2_CH_CERN -o /store/user/$USER/outputdir -t NanoTuples-[version] -i data.txt --num-cores 1 --send-external -s EventAwareLumiBased -n 100000 -j [json_file] --work-area crab_projects_data --dryrun`


A JSON file can be applied for data samples with the `-j` options.

Golden JSON, 2016:

```
https://cms-service-dqm.web.cern.ch/cms-service-dqm/CAF/certification/Collisions16/13TeV/Legacy_2016/Cert_271036-284044_13TeV_Legacy2016_Collisions16_JSON.txt
```

Golden JSON, 2017:

```
https://cms-service-dqm.web.cern.ch/cms-service-dqm/CAF/certification/Collisions17/13TeV/Legacy_2017/Cert_294927-306462_13TeV_UL2017_Collisions17_GoldenJSON.txt
```

Golden JSON, 2018:

```
https://cms-service-dqm.web.cern.ch/cms-service-dqm/CAF/certification/Collisions18/13TeV/Legacy_2018/Cert_314472-325175_13TeV_Legacy2018_Collisions18_JSON.txt
```

These command will perform a "dryrun" to print out the CRAB configuration files. Please check everything is correct (e.g., the output path, version number, requested number of cores, etc.) before submitting the actual jobs. To actually submit the jobs to CRAB, just remove the `--dryrun` option at the end.

**Step 3**: check job status

The status of the CRAB jobs can be checked with:

```bash
./crab.py --status --work-area crab_projects_*  --options "maxjobruntime=2500 maxmemory=2500" && ./crab.py --summary
```

Note that this will also **resubmit** failed jobs automatically.

The crab dashboard can also be used to get a quick overview of the job status:

- [https://monit-grafana.cern.ch/d/cmsTMGlobal/cms-tasks-monitoring-globalview?orgId=11](https://monit-grafana.cern.ch/d/cmsTMGlobal/cms-tasks-monitoring-globalview?orgId=11)

More options of this `crab.py` script can be found with:

```bash
./crab.py -h
```

-->
