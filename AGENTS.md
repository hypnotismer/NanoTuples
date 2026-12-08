# NanoTuples production workflow

- After completing code changes, commit and push them to GitHub branch `nanov15-finetune-xggg` before submitting or releasing production jobs.
- Workers clone the latest branch; do not add commit pinning or mandatory Git synchronization checks to the submission code.
- The default custom taggers are original AK15 GloParTv2 and AK15 Xggg finetune.
- Queued jobs fetch `submit/run_nano.sh` directly from the live EOS checkout. Prepare and test worker changes in an isolated checkout/worktree, push new dependencies first, then update the live checkout.
