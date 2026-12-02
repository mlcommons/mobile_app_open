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
"""ANE-native chunked Llama 3.1 8B building blocks for Core ML export."""

import gc
import glob
import json
import math
import shutil

import coremltools as ct
import coremltools.converters.mil.frontend.torch.ops as _ops
import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from coremltools.converters.mil import Builder as mb
from safetensors.torch import load_file

CTX = 3072
PREFILL_LEN = 1024
LM_HEAD_SPLITS = 8

# Work around NumPy 2.x scalar casting in coremltools' PyTorch frontend _cast op.
_orig_cast = _ops._cast


def _cast_numpy2(context, node, dtype, dtype_name):
    x = _ops._get_inputs(context, node, expected=1)[0]
    if x.can_be_folded_to_const() and not isinstance(x.val, dtype):
        res = mb.const(val=dtype(np.asarray(x.val).reshape(-1)[0]), name=node.name)
        context.add(res, node.name)
        return
    return _orig_cast(context, node, dtype, dtype_name)


_ops._cast = _cast_numpy2


class Cfg:
    """Llama model configuration extracted from HuggingFace config.json."""

    def __init__(self, d):
        self.hidden = d["hidden_size"]
        self.layers = d["num_hidden_layers"]
        self.heads = d["num_attention_heads"]
        self.kv = d["num_key_value_heads"]
        self.hd = d["head_dim"]
        self.inter = d["intermediate_size"]
        self.vocab = d["vocab_size"]
        self.eps = d["rms_norm_eps"]
        self.theta = d["rope_theta"]
        self.rs = d["rope_scaling"]


def rope_inv_freq(c):
    """Compute Llama 3.1 scaled RoPE inverse frequencies."""
    inv = 1.0 / (c.theta ** (torch.arange(0, c.hd, 2).float() / c.hd))
    r = c.rs
    factor = r["factor"]
    lo = r["low_freq_factor"]
    hi = r["high_freq_factor"]
    old = r["original_max_position_embeddings"]
    wl = 2 * math.pi / inv
    out = torch.where(wl > old / lo, inv / factor, inv)
    smooth = (old / wl - lo) / (hi - lo)
    sm = (1 - smooth) * inv / factor + smooth * inv
    medium = ~(wl < old / hi) & ~(wl > old / lo)
    return torch.where(medium, sm, out)


def rot(x, cos, sin):
    """Apply rotary position embeddings to [B, H, T, hd]."""
    h = x.shape[-1] // 2
    x1, x2 = x[..., :h], x[..., h:]
    return x * cos + torch.cat([-x2, x1], dim=-1) * sin


class RMS(nn.Module):
    """Standard RMSNorm over the last axis."""

    def __init__(self, n, eps):
        super().__init__()
        self.weight = nn.Parameter(torch.ones(n))
        self.eps = eps

    def forward(self, x):
        return x * torch.rsqrt(x.pow(2).mean(-1, keepdim=True) + self.eps) * self.weight


class Layer(nn.Module):
    """Transformer decoder layer with nn.Linear projections (used for PTQ)."""

    def __init__(self, c):
        super().__init__()
        self.c = c
        self.ln1 = RMS(c.hidden, c.eps)
        self.ln2 = RMS(c.hidden, c.eps)
        self.q = nn.Linear(c.hidden, c.heads * c.hd, bias=False)
        self.k = nn.Linear(c.hidden, c.kv * c.hd, bias=False)
        self.v = nn.Linear(c.hidden, c.kv * c.hd, bias=False)
        self.o = nn.Linear(c.heads * c.hd, c.hidden, bias=False)
        self.gate = nn.Linear(c.hidden, c.inter, bias=False)
        self.up = nn.Linear(c.hidden, c.inter, bias=False)
        self.down = nn.Linear(c.inter, c.hidden, bias=False)


def load_hf_fp16(path):
    """Load HuggingFace Llama 3.1 safetensors weights in fp16."""
    with open(f"{path}/config.json") as f:
        d = json.load(f)
    if "head_dim" not in d:
        d["head_dim"] = d["hidden_size"] // d["num_attention_heads"]
    c = Cfg(d)
    sd = {}
    for f in sorted(glob.glob(f"{path}/*.safetensors")):
        sd.update(load_file(f))

    inv_freq = rope_inv_freq(c)
    embed = nn.Embedding(c.vocab, c.hidden)
    embed.weight.data = sd["model.embed_tokens.weight"].to(torch.float16)
    norm = RMS(c.hidden, c.eps)
    norm.weight.data = sd["model.norm.weight"].to(torch.float16)
    lm_weight = sd.get("lm_head.weight", sd["model.embed_tokens.weight"]).to(torch.float16)

    layers = nn.ModuleList()
    for i in range(c.layers):
        layer = Layer(c)
        p = f"model.layers.{i}."
        layer.ln1.weight.data = sd[p + "input_layernorm.weight"].to(torch.float16)
        layer.ln2.weight.data = sd[p + "post_attention_layernorm.weight"].to(torch.float16)
        layer.q.weight.data = sd[p + "self_attn.q_proj.weight"].to(torch.float16)
        layer.k.weight.data = sd[p + "self_attn.k_proj.weight"].to(torch.float16)
        layer.v.weight.data = sd[p + "self_attn.v_proj.weight"].to(torch.float16)
        layer.o.weight.data = sd[p + "self_attn.o_proj.weight"].to(torch.float16)
        layer.gate.weight.data = sd[p + "mlp.gate_proj.weight"].to(torch.float16)
        layer.up.weight.data = sd[p + "mlp.up_proj.weight"].to(torch.float16)
        layer.down.weight.data = sd[p + "mlp.down_proj.weight"].to(torch.float16)
        layers.append(layer)

    del sd
    gc.collect()
    return c, inv_freq, embed, norm, lm_weight, layers


def to_conv1x1(linear: nn.Linear) -> nn.Conv2d:
    """Convert an nn.Linear to a 1x1 Conv2d for 4D ANE layout."""
    conv = nn.Conv2d(linear.in_features, linear.out_features, 1, bias=False).half()
    with torch.no_grad():
        conv.weight.copy_(linear.weight.unsqueeze(-1).unsqueeze(-1))
    return conv


class RMSNorm4D(nn.Module):
    """RMSNorm over channel dim of 4D [1, C, 1, T] tensors."""

    def __init__(self, rms):
        super().__init__()
        self.register_buffer("weight", rms.weight.detach().view(1, -1, 1, 1).to(torch.float16))
        self.eps = rms.eps

    def forward(self, x):
        return x * torch.rsqrt(x.pow(2).mean(dim=1, keepdim=True) + self.eps) * self.weight


class LayerANE(nn.Module):
    """ANE-native 4D Conv2d representation of a Llama decoder layer."""

    def __init__(self, layer):
        super().__init__()
        self.c = layer.c
        self.ln1 = RMSNorm4D(layer.ln1)
        self.ln2 = RMSNorm4D(layer.ln2)
        self.q = to_conv1x1(layer.q)
        self.k = to_conv1x1(layer.k)
        self.v = to_conv1x1(layer.v)
        self.o = to_conv1x1(layer.o)
        self.gate = to_conv1x1(layer.gate)
        self.up = to_conv1x1(layer.up)
        self.down = to_conv1x1(layer.down)


def run_layers(layers, inv_freq, x, position_ids, causal_mask, key_cache, value_cache, c, seq_len):
    """Run a contiguous slice of LayerANE modules with explicit KV cache."""
    g = c.heads // c.kv
    ang = position_ids.float().unsqueeze(-1) * inv_freq
    emb = torch.cat([ang, ang], dim=-1)
    cos = emb.cos().unsqueeze(1).to(x.dtype)
    sin = emb.sin().unsqueeze(1).to(x.dtype)
    mask = causal_mask.repeat(1, 1, g, 1)
    scale = c.hd ** -0.5
    new_k, new_v = [], []
    for i, layer in enumerate(layers):
        h = layer.ln1(x)
        q = layer.q(h).view(1, c.heads, c.hd, seq_len).transpose(2, 3)
        k = layer.k(h).view(1, c.kv, c.hd, seq_len).transpose(2, 3)
        v = layer.v(h).view(1, c.kv, c.hd, seq_len).transpose(2, 3)
        q = rot(q, cos, sin)
        k = rot(k, cos, sin)
        new_k.append(k.to(torch.float16))
        new_v.append(v.to(torch.float16))
        k_all = torch.cat([key_cache[i : i + 1].to(x.dtype), k], dim=2)
        v_all = torch.cat([value_cache[i : i + 1].to(x.dtype), v], dim=2)
        qg = q.reshape(1, c.kv, g * seq_len, c.hd)
        scores = torch.matmul(qg, k_all.transpose(-2, -1)) * scale + mask
        probs = F.softmax(scores, dim=-1)
        a = torch.matmul(probs, v_all)
        a = a.view(1, c.kv, g, seq_len, c.hd).transpose(3, 4).reshape(1, c.heads * c.hd, 1, seq_len)
        x = x + layer.o(a)
        h = layer.ln2(x)
        x = x + layer.down(F.silu(layer.gate(h)) * layer.up(h))
    return x, torch.cat(new_k, dim=0), torch.cat(new_v, dim=0)


class Chunk0(nn.Module):
    """First chunk: embedding + initial layers."""

    def __init__(self, c, inv_freq, embed, layers, seq_len):
        super().__init__()
        self.c = c
        self.embed = embed
        self.layers = layers
        self.seq_len = seq_len
        self.register_buffer("inv_freq", inv_freq, persistent=False)

    def forward(self, input_ids, position_ids, causal_mask, key_cache, value_cache):
        x = self.embed(input_ids).transpose(1, 2).unsqueeze(2)
        y, nk, nv = run_layers(
            self.layers, self.inv_freq, x, position_ids, causal_mask, key_cache, value_cache, self.c, self.seq_len
        )
        return y.squeeze(2).transpose(1, 2), nk, nv


class MidChunk(nn.Module):
    """Intermediate chunk: hidden [1, T, C] -> hidden_out [1, T, C]."""

    def __init__(self, c, inv_freq, layers, seq_len):
        super().__init__()
        self.c = c
        self.layers = layers
        self.seq_len = seq_len
        self.register_buffer("inv_freq", inv_freq, persistent=False)

    def forward(self, hidden3d, position_ids, causal_mask, key_cache, value_cache):
        hidden = hidden3d.transpose(1, 2).unsqueeze(2)
        y, nk, nv = run_layers(
            self.layers, self.inv_freq, hidden, position_ids, causal_mask, key_cache, value_cache, self.c, self.seq_len
        )
        return y.squeeze(2).transpose(1, 2), nk, nv


class Chunk1Prefill(nn.Module):
    """Final chunk (prefill): slices last_pos before RMSNorm and split LM head."""

    def __init__(self, c, inv_freq, layers, norm, lm_heads, seq_len):
        super().__init__()
        self.c = c
        self.layers = layers
        self.norm = norm
        self.lm_heads = lm_heads
        self.seq_len = seq_len
        self.register_buffer("inv_freq", inv_freq, persistent=False)

    def forward(self, hidden3d, position_ids, causal_mask, key_cache, value_cache, last_pos):
        hidden = hidden3d.transpose(1, 2).unsqueeze(2)
        x, nk, nv = run_layers(
            self.layers, self.inv_freq, hidden, position_ids, causal_mask, key_cache, value_cache, self.c, self.seq_len
        )
        x = torch.index_select(x, 3, last_pos)
        x = self.norm(x)
        logits = torch.cat([head(x) for head in self.lm_heads], dim=1).view(1, 1, -1)
        return logits, nk, nv


class Chunk1Decode(nn.Module):
    """Final chunk (decode, T=1): RMSNorm + split LM head."""

    def __init__(self, c, inv_freq, layers, norm, lm_heads):
        super().__init__()
        self.c = c
        self.layers = layers
        self.norm = norm
        self.lm_heads = lm_heads
        self.register_buffer("inv_freq", inv_freq, persistent=False)

    def forward(self, hidden3d, position_ids, causal_mask, key_cache, value_cache):
        hidden = hidden3d.transpose(1, 2).unsqueeze(2)
        x, nk, nv = run_layers(
            self.layers, self.inv_freq, hidden, position_ids, causal_mask, key_cache, value_cache, self.c, 1
        )
        x = self.norm(x)
        logits = torch.cat([head(x) for head in self.lm_heads], dim=1).view(1, 1, -1)
        return logits, nk, nv


def save_mf(prefill_path, decode_path, out_path):
    """Merge prefill and decode .mlpackages into a multifunction .mlpackage."""
    shutil.rmtree(out_path, ignore_errors=True)
    desc = ct.utils.MultiFunctionDescriptor()
    desc.add_function(prefill_path, src_function_name="main", target_function_name="prefill")
    desc.add_function(decode_path, src_function_name="main", target_function_name="decode")
    desc.default_function_name = "decode"
    ct.utils.save_multifunction(desc, out_path)
