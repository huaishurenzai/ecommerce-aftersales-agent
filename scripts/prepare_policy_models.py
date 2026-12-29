"""Install verified ONNX artifacts into the local knowledge service."""
import argparse
import hashlib
import shutil
import tempfile
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
FILES = {
    "small-zh-v1.5": ("75c43b069aac4d136ba6bc1122f995fedcfd2781",
        "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26",
        "15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc"),
    "reranker-base": ("280bcc27a84e0b898c251e06fddb25171bd9b101",
        "48564c5c7d3fa64d85d95e65414a542385f88b0f128fd8d4163fd7a57f2be05c",
        "dd98f3e67837d23210a6b7550c08cced4f61845b940ac45be3565840a10f3244"),
}


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--endpoint", choices=["https://huggingface.co", "https://hf-mirror.com"],
                        default="https://huggingface.co")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    directory = ROOT / ".local/rag"
    directory.mkdir(parents=True, exist_ok=True)
    for model, (revision, tokenizer, weights) in FILES.items():
        for filename, expected in [("tokenizer.json", tokenizer), ("onnx/model_quantized.onnx", weights)]:
            target = directory / f"{model}-{Path(filename).name}"
            if not target.exists() or digest(target) != expected:
                if args.check:
                    raise ValueError(f"Missing or invalid file: {target.name}")
                url = f"{args.endpoint}/Xenova/bge-{model}/resolve/{revision}/{filename}"
                with tempfile.TemporaryDirectory(dir=directory) as tmp:
                    part = Path(tmp) / target.name
                    with urlopen(url, timeout=180) as source, part.open("wb") as out:
                        shutil.copyfileobj(source, out)
                    if digest(part) != expected:
                        raise ValueError(f"Checksum mismatch for {target.name}")
                    part.replace(target)
            print("Verified", target.name)


if __name__ == "__main__":
    main()
