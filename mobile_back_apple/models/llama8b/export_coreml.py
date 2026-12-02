# Copyright 2026 The MLPerf Authors. All Rights Reserved.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
# ==============================================================================
"""Export 7-chunk (<=770 MB/chunk) ANE-native GPTQ-LUT mixed Llama 3.1 8B .mlpackages."""

import argparse
import gc
import os
import shutil
import sys

import coremltools as ct
import coremltools.optimize.coreml as cto
import numpy as np
import torch
import torch.nn as nn

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from llama8b_ane import (
    CTX,
    LM_HEAD_SPLITS,
    PREFILL_LEN,
    Chunk0,
    Chunk1Decode,
    Chunk1Prefill,
    LayerANE,
    MidChunk,
    RMSNorm4D,
    load_hf_fp16,
    save_mf,
)

# 3+5+5+5+5+6+3 = 32 layers -> every chunk <= ~770 MB (<1 GB iOS ANE limit).
CHUNK_RANGES = [(0, 3), (3, 8), (8, 13), (13, 18), (18, 23), (23, 29), (29, 32)]


def export_unique_lut(mod, ex_inputs, ct_inputs, out_name, out_path):
    """Trace, convert to MLProgram, and pack pre-quantized fp16 LUT weights via mode='unique'."""
    tr = torch.jit.trace(mod.half().eval(), ex_inputs)
    mlm = ct.convert(
        tr,
        inputs=ct_inputs,
        outputs=[
            ct.TensorType(out_name, dtype=np.float16),
            ct.TensorType("newKeys", dtype=np.float16),
            ct.TensorType("newValues", dtype=np.float16),
        ],
        minimum_deployment_target=ct.target.iOS18,
        compute_precision=ct.precision.FLOAT16,
        convert_to="mlprogram",
        skip_model_load=True,
    )
    del tr
    gc.collect()
    cfg = cto.OptimizationConfig(
        global_config=cto.OpPalettizerConfig(
            mode="unique",
            granularity="per_grouped_channel",
            group_size=16,
        )
    )
    q = cto.palettize_weights(mlm, cfg)
    del mlm
    gc.collect()
    q.save(out_path)
    del q
    gc.collect()


def export_chunk(args, chunk_idx, fn):
    """Export one function ('prefill', 'decode') or merge ('save') for chunk_idx."""
    os.makedirs(args.tmp_dir, exist_ok=True)
    os.makedirs(args.out_dir, exist_ok=True)
    pre_p = os.path.join(args.tmp_dir, f"c{chunk_idx}_pre.mlpackage")
    dec_p = os.path.join(args.tmp_dir, f"c{chunk_idx}_dec.mlpackage")
    out_p = os.path.join(args.out_dir, f"llama8b_lutm_c{chunk_idx}_ane.mlpackage")

    if fn == "save":
        save_mf(pre_p, dec_p, out_p)
        shutil.rmtree(pre_p, ignore_errors=True)
        shutil.rmtree(dec_p, ignore_errors=True)
        print("Saved", out_p, flush=True)
        return

    c, inv_freq, embed, norm, lm_weight, layers = load_hf_fp16(args.model_dir)
    ckpt = torch.load(args.ckpt, weights_only=True)
    layers.load_state_dict(ckpt["layers"])
    embed.weight.data.copy_(ckpt["embed"])
    lm_weight.copy_(ckpt["lm_weight"])
    del ckpt
    gc.collect()

    s, e = CHUNK_RANGES[chunk_idx]
    nl = e - s
    sub_layers = nn.ModuleList([LayerANE(layer) for layer in layers[s:e]])
    del layers
    gc.collect()

    kc = torch.zeros(nl, c.kv, CTX, c.hd, dtype=torch.float16)

    def cache_in(name):
        return ct.TensorType(name, shape=(nl, c.kv, CTX, c.hd), dtype=np.float16)

    seq_len = PREFILL_LEN if fn == "prefill" else 1
    mask_cols = CTX + seq_len
    pos_ex = torch.arange(seq_len, dtype=torch.long)[None] if seq_len > 1 else torch.zeros((1, 1), dtype=torch.long)
    mask_ex = torch.zeros((1, 1, seq_len, mask_cols), dtype=torch.float16)

    if chunk_idx == 0:
        del norm, lm_weight
        gc.collect()
        export_unique_lut(
            Chunk0(c, inv_freq, embed, sub_layers, seq_len),
            (torch.zeros((1, seq_len), dtype=torch.long), pos_ex, mask_ex, kc, kc),
            [
                ct.TensorType("input_ids", shape=(1, seq_len), dtype=np.int32),
                ct.TensorType("position_ids", shape=(1, seq_len), dtype=np.int32),
                ct.TensorType("causal_mask", shape=(1, 1, seq_len, mask_cols), dtype=np.float16),
                cache_in("keyCache"),
                cache_in("valueCache"),
            ],
            "hidden",
            pre_p if fn == "prefill" else dec_p,
        )
    elif chunk_idx < len(CHUNK_RANGES) - 1:
        del embed, norm, lm_weight
        gc.collect()
        export_unique_lut(
            MidChunk(c, inv_freq, sub_layers, seq_len),
            (torch.zeros((1, seq_len, c.hidden), dtype=torch.float16), pos_ex, mask_ex, kc, kc),
            [
                ct.TensorType("hidden", shape=(1, seq_len, c.hidden), dtype=np.float16),
                ct.TensorType("position_ids", shape=(1, seq_len), dtype=np.int32),
                ct.TensorType("causal_mask", shape=(1, 1, seq_len, mask_cols), dtype=np.float16),
                cache_in("keyCache"),
                cache_in("valueCache"),
            ],
            "hidden_out",
            pre_p if fn == "prefill" else dec_p,
        )
    else:
        del embed
        lm_heads = nn.ModuleList()
        for w in torch.chunk(lm_weight, LM_HEAD_SPLITS, dim=0):
            conv = nn.Conv2d(c.hidden, w.shape[0], 1, bias=False).half()
            with torch.no_grad():
                conv.weight.copy_(w.unsqueeze(-1).unsqueeze(-1))
            lm_heads.append(conv)
        del lm_weight
        norm4d = RMSNorm4D(norm)
        gc.collect()
        if fn == "prefill":
            export_unique_lut(
                Chunk1Prefill(c, inv_freq, sub_layers, norm4d, lm_heads, seq_len),
                (
                    torch.zeros((1, seq_len, c.hidden), dtype=torch.float16),
                    pos_ex,
                    mask_ex,
                    kc,
                    kc,
                    torch.tensor([seq_len - 1], dtype=torch.long),
                ),
                [
                    ct.TensorType("hidden", shape=(1, seq_len, c.hidden), dtype=np.float16),
                    ct.TensorType("position_ids", shape=(1, seq_len), dtype=np.int32),
                    ct.TensorType("causal_mask", shape=(1, 1, seq_len, mask_cols), dtype=np.float16),
                    cache_in("keyCache"),
                    cache_in("valueCache"),
                    ct.TensorType("last_pos", shape=(1,), dtype=np.int32),
                ],
                "logits",
                pre_p,
            )
        else:
            export_unique_lut(
                Chunk1Decode(c, inv_freq, sub_layers, norm4d, lm_heads),
                (torch.zeros((1, 1, c.hidden), dtype=torch.float16), pos_ex, mask_ex, kc, kc),
                [
                    ct.TensorType("hidden", shape=(1, 1, c.hidden), dtype=np.float16),
                    ct.TensorType("position_ids", shape=(1, 1), dtype=np.int32),
                    ct.TensorType("causal_mask", shape=(1, 1, 1, mask_cols), dtype=np.float16),
                    cache_in("keyCache"),
                    cache_in("valueCache"),
                ],
                "logits",
                dec_p,
            )


def main():
    ap = argparse.ArgumentParser(description="Export 7-chunk ANE GPTQ-LUT Llama 3.1 8B .mlpackages.")
    ap.add_argument("--model-dir", required=True, help="Path to HuggingFace Llama 3.1 8B Instruct directory.")
    ap.add_argument("--ckpt", required=True, help="Path to calibrated .pt checkpoint from quantize_gptq_lut.py.")
    ap.add_argument("--out-dir", required=True, help="Output directory for llama8b_lutm_c{0..6}_ane.mlpackage.")
    ap.add_argument("--tmp-dir", default="/tmp/mf_8b_lutm_tmp", help="Temporary directory for prefill/decode halves.")
    ap.add_argument("--chunk", type=int, choices=list(range(len(CHUNK_RANGES))), help="Chunk index (default: all).")
    ap.add_argument("--fn", choices=["prefill", "decode", "save"], help="Single step (default: prefill+decode+save).")
    args = ap.parse_args()

    chunks = [args.chunk] if args.chunk is not None else list(range(len(CHUNK_RANGES)))
    fns = [args.fn] if args.fn is not None else ["prefill", "decode", "save"]
    for chunk_idx in chunks:
        for fn in fns:
            export_chunk(args, chunk_idx, fn)


if __name__ == "__main__":
    main()
