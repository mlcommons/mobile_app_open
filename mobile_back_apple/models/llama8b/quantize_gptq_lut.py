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
"""WikiText-2 GPTQ + Hessian-weighted LUT calibration for Llama 3.1 8B (Plan B v2).

Produces mixed LUT6 (q, k, v, o, down, embed, lm_head) + LUT4 (gate, up)
grouped-channel (group_size=16) fp16 weights ready for coremltools mode="unique".
"""

import argparse
import math
import os
import sys
import time

import pyarrow.parquet as pq
import torch
import torch.nn.functional as F
from huggingface_hub import hf_hub_download
from tokenizers import Tokenizer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from llama8b_ane import load_hf_fp16, rot


def get_wikitext_tokens(model_dir, split_file, seqlen, max_seqs):
    """Load WikiText-2 split tokens with <|begin_of_text|> (128000) prepended per sequence."""
    p = hf_hub_download("Salesforce/wikitext", f"wikitext-2-raw-v1/{split_file}", repo_type="dataset")
    table = pq.read_table(p)
    texts = [x for x in table["text"].to_pylist() if x and len(x.strip()) > 0]
    tok = Tokenizer.from_file(os.path.join(model_dir, "tokenizer.json"))
    ids = tok.encode("\n\n".join(texts)).ids
    stride = seqlen - 1
    n = min(max_seqs, len(ids) // stride)
    chunks = [[128000] + ids[i * stride : (i + 1) * stride] for i in range(n)]
    return torch.tensor(chunks, dtype=torch.long)


@torch.no_grad()
def layer_forward(layer, x, cos, sin, mask, c):
    """Run one fp16 Layer and return outputs plus Hessian input activations."""
    batch, seq_len, _ = x.shape
    g = c.heads // c.kv
    h1 = layer.ln1(x)
    q = layer.q(h1).view(batch, seq_len, c.heads, c.hd).transpose(1, 2)
    k = layer.k(h1).view(batch, seq_len, c.kv, c.hd).transpose(1, 2)
    v = layer.v(h1).view(batch, seq_len, c.kv, c.hd).transpose(1, 2)
    q = rot(q, cos, sin)
    k = rot(k, cos, sin)
    kk = k.repeat_interleave(g, dim=1)
    vv = v.repeat_interleave(g, dim=1)
    a = F.scaled_dot_product_attention(q, kk, vv, attn_mask=mask)
    attn_in = a.transpose(1, 2).reshape(batch, seq_len, c.heads * c.hd)
    x = x + layer.o(attn_in)
    h2 = layer.ln2(x)
    mlp_in = F.silu(layer.gate(h2)) * layer.up(h2)
    x = x + layer.down(mlp_in)
    return x, h1, attn_in, h2, mlp_in


@torch.no_grad()
def eval_ppl(c, inv_freq, embed, norm, lm_weight, layers, val_seqs, dev):
    """Compute validation perplexity across tokenized WikiText-2 sequences."""
    n_seqs, seq_len = val_seqs.shape
    ang = torch.arange(seq_len, device=dev).float().view(1, seq_len, 1) * inv_freq.to(dev)
    emb = torch.cat([ang, ang], dim=-1)
    cos = emb.cos().unsqueeze(1).half()
    sin = emb.sin().unsqueeze(1).half()
    mask = torch.triu(
        torch.full((seq_len, seq_len), float("-inf"), device=dev, dtype=torch.float16), diagonal=1
    ).view(1, 1, seq_len, seq_len)

    embed = embed.to(dev)
    x = embed(val_seqs.to(dev)).cpu()
    embed = embed.cpu()

    for layer in layers:
        layer = layer.to(dev)
        outs = []
        for i in range(0, n_seqs, 4):
            xb = x[i : i + 4].to(dev)
            yb, _, _, _, _ = layer_forward(layer, xb, cos, sin, mask, c)
            outs.append(yb.cpu())
        x = torch.cat(outs, dim=0)
        layer = layer.cpu()

    norm = norm.to(dev)
    lm_w = lm_weight.to(dev)
    nll = 0.0
    count = 0
    for i in range(n_seqs):
        xb = norm(x[i : i + 1].to(dev))
        logits = F.linear(xb[:, :-1, :], lm_w).float()
        targets = val_seqs[i : i + 1, 1:].to(dev)
        nll += F.cross_entropy(logits.view(-1, logits.size(-1)), targets.view(-1), reduction="sum").item()
        count += targets.numel()
    norm = norm.cpu()
    return math.exp(nll / count)


@torch.no_grad()
def weighted_kmeans_out_groups(w_in, col_imp, nbits, group_size=16, n_iters=12, dev="mps"):
    """Compute Hessian-weighted fp16 LUT centroids per output-channel group."""
    rows, cols = w_in.shape
    ng = rows // group_size
    imp = (col_imp / col_imp.mean().clamp(min=1e-8)).clamp(min=0.05, max=20.0)
    imp_rep = imp.to(dev).view(1, cols).expand(group_size, cols).reshape(1, group_size * cols)
    k = 1 << nbits
    grid = torch.linspace(0.0, 1.0, k, device=dev, dtype=torch.float32).view(1, 1, k)
    c_all = torch.empty((ng, k), dtype=torch.float32, device="cpu")
    bs = 32 if nbits >= 6 else 64
    for g0 in range(0, ng, bs):
        g1 = min(g0 + bs, ng)
        wg = w_in[g0 * group_size : g1 * group_size].to(dev).float().view(g1 - g0, group_size * cols)
        wmin = wg.amin(dim=-1, keepdim=True)
        wmax = wg.amax(dim=-1, keepdim=True)
        cg = (wmin + (wmax - wmin) * grid.squeeze(0)).unsqueeze(1)
        x = wg.unsqueeze(-1)
        for _ in range(n_iters):
            idx = (x - cg).abs().argmin(dim=-1)
            one_hot = torch.nn.functional.one_hot(idx, num_classes=k).float() * imp_rep.unsqueeze(-1)
            counts = one_hot.sum(dim=1).clamp(min=1e-6)
            sums = (x * one_hot).sum(dim=1)
            new_c = (sums / counts).unsqueeze(1)
            empty = (one_hot.sum(dim=1) <= 1e-6).unsqueeze(1)
            cg = torch.where(empty, cg, new_c)
        c_all[g0:g1] = cg.squeeze(1).cpu()
    return c_all.half()


def gptq_lut_quantize(w_in, h_in, nbits, group_size=16, damp_pct=0.01, dev="mps"):
    """Quantize a weight matrix using blockwise GPTQ snapped to grouped fp16 LUT centroids."""
    w = w_in.detach().float().cpu().clone()
    h = h_in.detach().float().cpu().clone()
    rows, cols = w.shape
    dead = torch.diag(h) == 0
    h[dead, dead] = 1.0
    w[:, dead] = 0.0
    damp = damp_pct * torch.mean(torch.diag(h))
    diag = torch.arange(cols)
    h[diag, diag] += damp

    col_imp = torch.diag(h).clamp(min=1e-8).sqrt()
    centroids = weighted_kmeans_out_groups(w, col_imp, nbits=nbits, group_size=group_size, dev=dev).float()
    c_row = centroids.unsqueeze(1).expand(rows // group_size, group_size, centroids.shape[1]).reshape(rows, -1)

    for extra in (0.0, 10.0, 100.0):
        h_damped = h.clone()
        if extra > 0.0:
            h_damped[diag, diag] += extra * damp
        try:
            chol = torch.linalg.cholesky(h_damped)
            inv = torch.cholesky_inverse(chol)
            h_inv = torch.linalg.cholesky(inv, upper=True)
            break
        except RuntimeError:
            if extra == 100.0:
                raise

    q_out = torch.zeros_like(w)
    bsize = 256
    for i1 in range(0, cols, bsize):
        i2 = min(i1 + bsize, cols)
        count = i2 - i1
        w1 = w[:, i1:i2].clone()
        q1 = torch.zeros_like(w1)
        err1 = torch.zeros_like(w1)
        h_inv1 = h_inv[i1:i2, i1:i2]

        for i in range(count):
            col_w = w1[:, i]
            d = h_inv1[i, i]
            idx = (col_w.unsqueeze(1) - c_row).abs().argmin(dim=1)
            q_col = c_row[torch.arange(rows), idx]
            q1[:, i] = q_col
            err = (col_w - q_col) / d
            if i + 1 < count:
                w1[:, i + 1 :].addcmul_(err.unsqueeze(1), h_inv1[i, i + 1 :].unsqueeze(0), value=-1.0)
            err1[:, i] = err

        q_out[:, i1:i2] = q1
        if i2 < cols:
            w[:, i2:].addmm_(err1, h_inv[i1:i2, i2:], beta=1.0, alpha=-1.0)

    return q_out.to(torch.float16)


@torch.no_grad()
def quantize_table_lut(w_in, nbits=6, group_size=16, dev="mps"):
    """Quantize embedding or LM-head weight table with unweighted grouped k-means LUT."""
    rows, cols = w_in.shape
    ng = rows // group_size
    centroids = (
        weighted_kmeans_out_groups(w_in, torch.ones(cols), nbits=nbits, group_size=group_size, dev=dev)
        .to(dev)
        .float()
    )
    out = torch.empty_like(w_in)
    bs = 64
    for g0 in range(0, ng, bs):
        g1 = min(g0 + bs, ng)
        wg = w_in[g0 * group_size : g1 * group_size].to(dev).float().view(g1 - g0, group_size * cols)
        cg = centroids[g0:g1]
        idx = (wg.unsqueeze(-1) - cg.unsqueeze(1)).abs().argmin(dim=-1)
        out[g0 * group_size : g1 * group_size] = torch.gather(cg, -1, idx).view((g1 - g0) * group_size, cols).half()
    return out.cpu()


def main():
    ap = argparse.ArgumentParser(description="WikiText-2 GPTQ-LUT mixed calibration for Llama 3.1 8B.")
    ap.add_argument("--model-dir", required=True, help="Path to HuggingFace Llama 3.1 8B Instruct directory.")
    ap.add_argument("--out", required=True, help="Output .pt checkpoint path.")
    ap.add_argument("--cal-seqs", type=int, default=64)
    ap.add_argument("--val-seqs", type=int, default=16)
    ap.add_argument("--seqlen", type=int, default=512)
    args = ap.parse_args()

    dev = "mps" if torch.backends.mps.is_available() else "cpu"
    print("Device:", dev, flush=True)
    t0 = time.time()
    cal_seqs = get_wikitext_tokens(args.model_dir, "train-00000-of-00001.parquet", args.seqlen, args.cal_seqs)
    val_seqs = get_wikitext_tokens(args.model_dir, "validation-00000-of-00001.parquet", args.seqlen, args.val_seqs)
    c, inv_freq, embed, norm, lm_weight, layers = load_hf_fp16(args.model_dir)
    # Guard all-zero unused special-token rows in embed.weight against 0/0 scale NaNs in coremltools.
    zero_rows = embed.weight.data.abs().amax(dim=1) == 0
    if zero_rows.any():
        embed.weight.data[zero_rows] = 1e-5
    print(f"Model loaded in {time.time() - t0:.1f}s", flush=True)

    t1 = time.time()
    n_seqs, seq_len = cal_seqs.shape
    ang = torch.arange(seq_len, device=dev).float().view(1, seq_len, 1) * inv_freq.to(dev)
    emb = torch.cat([ang, ang], dim=-1)
    cos = emb.cos().unsqueeze(1).half()
    sin = emb.sin().unsqueeze(1).half()
    mask = torch.triu(
        torch.full((seq_len, seq_len), float("-inf"), device=dev, dtype=torch.float16), diagonal=1
    ).view(1, 1, seq_len, seq_len)

    embed = embed.to(dev)
    x = embed(cal_seqs.to(dev)).cpu()
    embed = embed.cpu()

    for idx, layer in enumerate(layers):
        tl = time.time()
        layer = layer.to(dev)
        h_qkv = torch.zeros((c.hidden, c.hidden), dtype=torch.float32, device=dev)
        h_o = torch.zeros((c.heads * c.hd, c.heads * c.hd), dtype=torch.float32, device=dev)
        h_mlp = torch.zeros((c.hidden, c.hidden), dtype=torch.float32, device=dev)
        h_down = torch.zeros((c.inter, c.inter), dtype=torch.float32, device=dev)

        ntok = float(n_seqs * seq_len)
        for i in range(0, n_seqs, 4):
            xb = x[i : i + 4].to(dev)
            _, h1, attn_in, h2, mlp_in = layer_forward(layer, xb, cos, sin, mask, c)
            a1 = h1.reshape(-1, h1.shape[-1]).float()
            a2 = attn_in.reshape(-1, attn_in.shape[-1]).float()
            a3 = h2.reshape(-1, h2.shape[-1]).float()
            a4 = mlp_in.reshape(-1, mlp_in.shape[-1]).float()
            h_qkv += (2.0 / ntok) * (a1.T @ a1)
            h_o += (2.0 / ntok) * (a2.T @ a2)
            h_mlp += (2.0 / ntok) * (a3.T @ a3)
            h_down += (2.0 / ntok) * (a4.T @ a4)

        for mod, h_mat, nb in [
            (layer.q, h_qkv, 6),
            (layer.k, h_qkv, 6),
            (layer.v, h_qkv, 6),
            (layer.o, h_o, 6),
            (layer.gate, h_mlp, 4),
            (layer.up, h_mlp, 4),
            (layer.down, h_down, 6),
        ]:
            mod.weight.data.copy_(gptq_lut_quantize(mod.weight.data, h_mat, nbits=nb, group_size=16, dev=dev).to(dev))

        outs = []
        for i in range(0, n_seqs, 4):
            xb = x[i : i + 4].to(dev)
            yb, _, _, _, _ = layer_forward(layer, xb, cos, sin, mask, c)
            outs.append(yb.cpu())
        x = torch.cat(outs, dim=0)
        layer = layer.cpu()
        del h_qkv, h_o, h_mlp, h_down
        if dev == "mps":
            torch.mps.empty_cache()
        print(f"  GPTQ-LUT layer {idx:2d}/{c.layers - 1} done in {time.time() - tl:.1f}s", flush=True)

    embed.weight.data.copy_(quantize_table_lut(embed.weight.data, nbits=6, group_size=16, dev=dev))
    lm_weight.copy_(quantize_table_lut(lm_weight, nbits=6, group_size=16, dev=dev))
    print(f"GPTQ-LUT total time: {time.time() - t1:.1f}s", flush=True)

    ppl = eval_ppl(c, inv_freq, embed, norm, lm_weight, layers, val_seqs, dev)
    print(f"PPL GPTQ-LUT mixed (LUT6 q/k/v/o/down/embed/lm_head + LUT4 gate/up): {ppl:.4f}", flush=True)

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    torch.save({"layers": layers.state_dict(), "embed": embed.weight.data, "lm_weight": lm_weight}, args.out)
    print("Saved", args.out, flush=True)


if __name__ == "__main__":
    main()
