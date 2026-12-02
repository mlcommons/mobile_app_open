#!/usr/bin/env python3
# coding: utf-8

# Copyright 2026 The MLPerf Authors. All Rights Reserved.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


PATCH_PATH = Path(__file__).resolve().parent / 'ml_stable_diffusion.patch'
DEFAULT_MODEL_VERSION = 'stable-diffusion-v1-5/stable-diffusion-v1-5'


def quantize_unet(src: Path, dst: Path, mode: str) -> None:
  """Compress a Core ML UNet .mlpackage using W8 linear or k-means palettization."""
  if not src.exists():
    raise FileNotFoundError(f'Input UNet .mlpackage not found: {src}')

  import coremltools as ct
  import coremltools.optimize.coreml as cto

  m = ct.models.MLModel(str(src), skip_model_load=True)
  if mode == 'w8':
    cfg = cto.OptimizationConfig(
      global_config=cto.OpLinearQuantizerConfig(
        mode='linear_symmetric',
        dtype='int8',
        granularity='per_channel',
      )
    )
    out = cto.linear_quantize_weights(m, cfg)
  elif mode in ('pal6', 'pal4'):
    cfg = cto.OptimizationConfig(
      global_config=cto.OpPalettizerConfig(
        mode='kmeans',
        nbits=int(mode[3:]),
      )
    )
    out = cto.palettize_weights(m, cfg)
  else:
    raise ValueError(f'Unsupported quantization mode: {mode}')

  dst.parent.mkdir(parents=True, exist_ok=True)
  if dst.exists():
    shutil.rmtree(dst)
  out.save(str(dst))
  print(f'Saved quantized UNet ({mode}) to {dst}')


def _ensure_patched(ml_sd_dir: Path, apply_patch: bool) -> None:
  """Verify ml-stable-diffusion has the runtime compatibility patch applied."""
  torch2coreml = ml_sd_dir / 'python_coreml_stable_diffusion' / 'torch2coreml.py'
  if not torch2coreml.exists():
    raise SystemExit(
      f'Could not find python_coreml_stable_diffusion/torch2coreml.py under {ml_sd_dir}'
    )

  if '_cast_numpy2' in torch2coreml.read_text(encoding='utf-8'):
    return

  if apply_patch:
    print(f'Applying {PATCH_PATH} to {ml_sd_dir}...')
    subprocess.run(
      ['git', '-C', str(ml_sd_dir), 'apply', str(PATCH_PATH)],
      check=True,
    )
    return

  raise SystemExit(
    f'{torch2coreml} is missing the compatibility patch. Apply it with:\n'
    f'  git -C "{ml_sd_dir}" apply "{PATCH_PATH}"\n'
    'or re-run with --apply-patch.'
  )


def _find_exported_package(export_dir: Path, keyword: str) -> Path:
  """Locate a converted .mlpackage produced by apple/ml-stable-diffusion."""
  matches = [
    p for p in sorted(export_dir.rglob('*.mlpackage'))
    if keyword in p.name and 'chunk' not in p.name
  ]
  if len(matches) != 1:
    raise RuntimeError(
      f'Expected 1 non-chunk {keyword} .mlpackage in {export_dir}, found: {matches}'
    )
  return matches[0]


def _install_package(src: Path, dst: Path) -> None:
  """Move or copy an exported .mlpackage directory to a standardized path."""
  if dst.exists():
    shutil.rmtree(dst)
  shutil.move(str(src), str(dst))
  print(f'Saved {dst}')


def cmd_convert(args: argparse.Namespace) -> None:
  ml_sd_dir = args.ml_stable_diffusion_dir.resolve()
  _ensure_patched(ml_sd_dir, args.apply_patch)

  output_dir = args.output_dir.resolve()
  output_dir.mkdir(parents=True, exist_ok=True)

  env = os.environ.copy()
  existing_pp = env.get('PYTHONPATH', '')
  env['PYTHONPATH'] = (
    f'{ml_sd_dir}{os.pathsep}{existing_pp}' if existing_pp else str(ml_sd_dir)
  )

  with tempfile.TemporaryDirectory(prefix='sd_fp16_', dir=str(output_dir)) as tmp:
    fp16_dir = Path(tmp)
    cmd = [
      sys.executable,
      '-m',
      'python_coreml_stable_diffusion.torch2coreml',
      '--model-version',
      args.model_version,
      '--convert-text-encoder',
      '--convert-vae-decoder',
      '--convert-unet',
      '--attention-implementation',
      args.attention_implementation,
      '--compute-unit',
      args.compute_unit,
      '-o',
      str(fp16_dir),
    ]
    print('Running:', ' '.join(cmd))
    subprocess.run(cmd, env=env, check=True)

    _install_package(
      _find_exported_package(fp16_dir, 'text_encoder'),
      output_dir / 'text_encoder.mlpackage',
    )
    _install_package(
      _find_exported_package(fp16_dir, 'vae_decoder'),
      output_dir / 'vae_decoder.mlpackage',
    )
    unet_fp16 = output_dir / 'unet.mlpackage'
    _install_package(_find_exported_package(fp16_dir, 'unet'), unet_fp16)

  if args.unet_quant != 'none':
    quantize_unet(
      unet_fp16,
      output_dir / f'unet_{args.unet_quant}.mlpackage',
      args.unet_quant,
    )


def cmd_quantize(args: argparse.Namespace) -> None:
  quantize_unet(args.src.resolve(), args.dst.resolve(), args.mode)


def build_parser() -> argparse.ArgumentParser:
  parser = argparse.ArgumentParser(
    description=(
      'Convert Stable Diffusion 1.5 to Core ML (.mlpackage) via '
      'apple/ml-stable-diffusion and compress UNet weights (W8 or k-means).'
    )
  )
  subparsers = parser.add_subparsers(dest='command', required=True)

  p_conv = subparsers.add_parser(
    'convert',
    help='Convert Text Encoder, UNet (FP16 + optional W8/pal6/pal4), and VAE Decoder.',
  )
  p_conv.add_argument(
    '--ml-stable-diffusion-dir',
    type=Path,
    required=True,
    help='Path to cloned apple/ml-stable-diffusion repository (tested on commit ea2805d).',
  )
  p_conv.add_argument(
    '--model-version',
    default=DEFAULT_MODEL_VERSION,
    help=f'Hugging Face repo ID or local diffusers dir (default: {DEFAULT_MODEL_VERSION}).',
  )
  p_conv.add_argument(
    '--output-dir',
    type=Path,
    required=True,
    help='Directory where text_encoder.mlpackage, unet.mlpackage, and vae_decoder.mlpackage will be written.',
  )
  p_conv.add_argument(
    '--unet-quant',
    choices=['w8', 'pal6', 'pal4', 'none'],
    default='w8',
    help='UNet weight compression to apply after FP16 export (default: w8).',
  )
  p_conv.add_argument(
    '--attention-implementation',
    default='SPLIT_EINSUM_V2',
    help='Attention implementation passed to torch2coreml (default: SPLIT_EINSUM_V2).',
  )
  p_conv.add_argument(
    '--compute-unit',
    default='CPU_AND_NE',
    help='Core ML compute unit passed to torch2coreml (default: CPU_AND_NE).',
  )
  p_conv.add_argument(
    '--apply-patch',
    action='store_true',
    help='Automatically apply ml_stable_diffusion.patch if torch2coreml.py is unpatched.',
  )
  p_conv.set_defaults(func=cmd_convert)

  p_quant = subparsers.add_parser(
    'quantize',
    help='Quantize or palettize an existing FP16 Core ML UNet .mlpackage.',
  )
  p_quant.add_argument('src', type=Path, help='Input FP16 UNet .mlpackage directory.')
  p_quant.add_argument('dst', type=Path, help='Output compressed UNet .mlpackage directory.')
  p_quant.add_argument(
    '--mode',
    choices=['w8', 'pal6', 'pal4'],
    default='w8',
    help='Compression mode: w8 (int8 per-channel linear symmetric), pal6, or pal4 (default: w8).',
  )
  p_quant.set_defaults(func=cmd_quantize)

  return parser


def main() -> None:
  parser = build_parser()
  args = parser.parse_args()
  args.func(args)


if __name__ == '__main__':
  main()
