"""AK15 model registry shared by submission, worker downloads and cmsRun."""

from pathlib import Path
import subprocess
import sys
from typing import NamedTuple


class Model(NamedTuple):
    module: str
    producer: str
    directory: str
    url: str


MODELS = {
    "Xggg": Model(
        "pfMassDecorrelatedXgggFinetuneV2_cff", "pfMassDecorrelatedXgggFinetuneV2",
        "V02_xggg_finetune", "https://zkou.web.cern.ch/tmp/V02_xggg_finetune/model_opset14.onnx",
    ),
    "GloParTv2": Model(
        "pfMassDecorrelatedInclParticleTransformerV2_cff", "pfMassDecorrelatedInclParticleTransformerAK15V2",
        "V02", "https://coli.web.cern.ch/coli/repo/NanoTuples_data/InclParticleTransformer-MD/ak15/V02/model.onnx",
    ),
}


if __name__ == "__main__":
    for name in sys.argv[1:]:
        model = MODELS[name]
        target = Path(__file__).resolve().parents[2] / "data/InclParticleTransformer-MD/ak15" / model.directory
        subprocess.run(["wget", model.url, "-O", str(target / "model.onnx")], check=True)
