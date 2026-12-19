#!/usr/bin/env python3
"""AOT-compile a .tflite model for Apple CoreAI (portable .aimodel bundle)."""

import argparse
from pathlib import Path
import tempfile

from ai_edge_litert.aot import aot_compile
from ai_edge_litert.aot.vendors.apple_coreai import apple_coreai_backend  # noqa: F401
from ai_edge_litert.aot.vendors.apple_coreai import target as apple_coreai_target
from ai_edge_litert.tools import flatbuffer_utils


def specialize_static_shapes(src: Path, dst: Path, batch_size: int | None = None) -> int:
    """Replace dynamic (-1) shapeSignature entries with concrete tensor shapes."""
    model = flatbuffer_utils.read_model(str(src))
    fixed = 0
    for sg in model.subgraphs:
        for tensor in sg.tensors:
            if tensor.shapeSignature is not None and any(
                d < 0 for d in tensor.shapeSignature
            ):
                if batch_size is not None and len(tensor.shapeSignature) > 0 and tensor.shapeSignature[0] == -1:
                    tensor.shape[0] = batch_size
                tensor.shapeSignature = [int(d) for d in tensor.shape]
                fixed += 1
    flatbuffer_utils.write_model(model, str(dst))
    return fixed


def main() -> None:
    parser = argparse.ArgumentParser(
        description="AOT-compile a .tflite model into a portable Apple CoreAI .tflite"
    )
    parser.add_argument("input_model", type=Path, help="Path to input .tflite model")
    parser.add_argument(
        "-o",
        "--output-dir",
        type=Path,
        required=True,
        help="Directory for compiled output .tflite",
    )
    parser.add_argument(
        "--static-shapes",
        action="store_true",
        help="Specialize dynamic (-1) shapeSignature entries to concrete tensor shapes before compiling",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=None,
        help="Override dynamic batch dimension (-1 at dim 0) when --static-shapes is set",
    )
    args = parser.parse_args()

    args.output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmpdir:
        model_path = args.input_model
        if args.static_shapes:
            specialized = Path(tmpdir) / f"{args.input_model.stem}_static.tflite"
            fixed = specialize_static_shapes(model_path, specialized, batch_size=args.batch_size)
            print(f"Specialized {fixed} dynamic shapeSignature tensors -> {specialized}")
            model_path = specialized
        result = aot_compile.aot_compile(
            str(model_path),
            output_dir=str(args.output_dir),
            target=apple_coreai_target.Target(),
        )
        if not result.models_with_backend:
            raise SystemExit("AOT compilation produced no output models.")
        for backend, compiled_model in result.models_with_backend:
            print(f"[{backend}] compiled -> {compiled_model}")


if __name__ == "__main__":
    main()
