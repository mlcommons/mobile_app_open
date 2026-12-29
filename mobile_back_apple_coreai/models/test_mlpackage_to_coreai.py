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
"""Unit tests for mlpackage_to_coreai MIL-to-CoreAI lowering."""

from collections import OrderedDict
import importlib
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


class _DummyValue:
    def __init__(self, op, shape=None, *args, **kwargs):
        self.op = op
        self.type = types.SimpleNamespace(shape=shape or [])
        self.args = args
        self.kwargs = kwargs


class _DummyContext:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class _DummyModule:
    @classmethod
    def create(cls):
        return _DummyContext()


class _DummyGraphOp:
    def __init__(self, name, input_types, result_types, input_names, loc):
        self.arguments = [_DummyValue("arg", list(s), n) for (s, _), n in zip(input_types, input_names)]
        self.block = _DummyContext()
        self.outputs_dict = None

    def set_outputs_spec_from_dict(self, out_dict):
        self.outputs_dict = out_dict


class _DummyTensorType:
    def __init__(self, shape, dtype):
        self.shape = shape
        self.dtype = dtype

    def _to_mlir(self):
        return (tuple(self.shape), self.dtype)


def _install_stubs():
    try:
        importlib.import_module("coreai.authoring")
        importlib.import_module("coremltools")
        importlib.import_module("ml_dtypes")
        return False
    except ImportError:
        pass

    recorded = []
    coreai_mod = types.ModuleType("coreai")
    authoring = types.ModuleType("coreai.authoring")
    ops_mod = types.ModuleType("coreai.authoring._ops")
    ops_mod.unwrap_value = lambda v: v
    const_mod = types.ModuleType("coreai.authoring.constant")
    const_mod.constant = lambda arr: _DummyValue("const", list(np.asarray(arr).shape), arr)
    func_mod = types.ModuleType("coreai.authoring.func")
    func_mod.Value = object

    for k, v in [
        ("float32", "f32"),
        ("float16", "f16"),
        ("int32", "i32"),
        ("int16", "i16"),
        ("uint16", "u16"),
        ("int64", "i64"),
        ("int8", "i8"),
        ("uint8", "u8"),
        ("bool_", "bool"),
    ]:
        setattr(authoring, k, v)
    authoring.Context = _DummyContext
    authoring.Module = _DummyModule
    authoring.TensorType = _DummyTensorType
    authoring.AIProgram = lambda mod: types.SimpleNamespace(save_asset=lambda p: None)
    authoring._ops = ops_mod
    authoring.constant = const_mod
    authoring.func = func_mod

    def _make_op(fn_name):
        def _fn(*args, **kwargs):
            recorded.append((fn_name, args, kwargs))
            shape = None
            if fn_name == "reshape" and len(args) >= 2:
                shape = list(args[1])
            elif fn_name == "gather_nd" and len(args) >= 2:
                xs = list(args[0].type.shape)
                is_ = list(args[1].type.shape)
                shape = is_[:-1] + xs[is_[-1]:]
            elif args and hasattr(args[0], "type"):
                shape = list(args[0].type.shape)
            return _DummyValue(fn_name, shape, *args, **kwargs)
        return _fn

    for fn in (
        "broadcasting_add", "broadcasting_sub", "broadcasting_mul", "broadcasting_divide",
        "broadcasting_pow", "broadcasting_or", "broadcasting_greater", "broadcasting_equal",
        "broadcasting_where", "mul", "sqrt", "rsqrt", "sin", "cos", "silu", "gelu",
        "sigmoid", "softmax", "reduce_mean", "reduce_sum", "argmax", "cast", "reshape", "transpose",
        "tile", "concat", "split", "slice_", "gather_nd", "gather_along_axis", "pad",
        "conv2d", "batch_matmul", "interpolate", "dequantize", "lut_to_dense",
    ):
        setattr(authoring, fn, _make_op(fn))

    compiler_mod = types.ModuleType("coreai._compiler")
    dialects_mod = types.ModuleType("coreai._compiler.dialects")
    coreai_dialect = types.ModuleType("coreai._compiler.dialects.coreai")
    coreai_dialect.GraphOp = _DummyGraphOp
    ir_mod = types.ModuleType("coreai._compiler.ir")
    ir_mod.Location = types.SimpleNamespace(unknown=lambda: None)

    coreai_mod.authoring = authoring
    coreai_mod._compiler = compiler_mod
    compiler_mod.dialects = dialects_mod
    compiler_mod.ir = ir_mod
    dialects_mod.coreai = coreai_dialect

    ct_mod = types.ModuleType("coremltools")
    ct_mod.models = types.SimpleNamespace(MLModel=object)
    ct_conv = types.ModuleType("coremltools.converters")
    ct_mil = types.ModuleType("coremltools.converters.mil")
    ct_fe = types.ModuleType("coremltools.converters.mil.frontend")
    ct_mp = types.ModuleType("coremltools.converters.mil.frontend.milproto")
    ct_load = types.ModuleType("coremltools.converters.mil.frontend.milproto.load")
    ct_load.load = lambda *a, **kw: None

    ml_dtypes_mod = types.ModuleType("ml_dtypes")
    ml_dtypes_mod.uint4 = np.uint8
    ml_dtypes_mod.uint2 = np.uint8

    sys.modules.update({
        "coreai": coreai_mod,
        "coreai.authoring": authoring,
        "coreai.authoring._ops": ops_mod,
        "coreai.authoring.constant": const_mod,
        "coreai.authoring.func": func_mod,
        "coreai._compiler": compiler_mod,
        "coreai._compiler.dialects": dialects_mod,
        "coreai._compiler.dialects.coreai": coreai_dialect,
        "coreai._compiler.ir": ir_mod,
        "coremltools": ct_mod,
        "coremltools.converters": ct_conv,
        "coremltools.converters.mil": ct_mil,
        "coremltools.converters.mil.frontend": ct_fe,
        "coremltools.converters.mil.frontend.milproto": ct_mp,
        "coremltools.converters.mil.frontend.milproto.load": ct_load,
        "ml_dtypes": ml_dtypes_mod,
    })
    authoring._recorded = recorded
    return True


_USING_STUBS = _install_stubs()
import mlpackage_to_coreai as mc  # noqa: E402


class TestMlpackageToCoreAI(unittest.TestCase):
    def test_gather_nd_and_broadcast_align(self):
        ir = {
            "functions": OrderedDict([
                ("main", {
                    "inputs": [("input_ids", [1, 77], "int32")],
                    "ops": [
                        ("const", {"val": ("const", np.zeros((49408, 768), dtype=np.float16))}, [("w", [49408, 768], "fp16")]),
                        ("const", {"val": ("const", np.array(0, dtype=np.int32))}, [("ax", [], "int32")]),
                        ("const", {"val": ("const", np.zeros((77, 768), dtype=np.float16))}, [("pos", [77, 768], "fp16")]),
                        ("gather", {"x": ("var", "w"), "indices": ("var", "input_ids"), "axis": ("var", "ax")}, [("emb", [1, 77, 768], "fp16")]),
                        ("add", {"x": ("var", "emb"), "y": ("var", "pos")}, [("out", [1, 77, 768], "fp16")]),
                    ],
                    "outputs": ["out"],
                })
            ])
        }
        if _USING_STUBS:
            mc._ensure_coreai()
            mc.ca._recorded.clear()
        with tempfile.TemporaryDirectory() as td:
            mc.build_coreai_from_ir(ir, Path(td) / "out.aimodel")
        if _USING_STUBS:
            ops = [name for name, _, _ in mc.ca._recorded]
            self.assertIn("gather_nd", ops)
            self.assertIn("broadcasting_add", ops)

    def test_einsum_and_upsample_lowering(self):
        ir = {
            "functions": OrderedDict([
                ("main", {
                    "inputs": [
                        ("a", [2, 40, 1, 77], "fp16"),
                        ("b", [2, 77, 1, 512], "fp16"),
                        ("img", [1, 64, 32, 32], "fp16"),
                    ],
                    "ops": [
                        ("const", {"val": ("const", np.array("bchk,bkhq->bchq"))}, [("eq", [], "str")]),
                        ("const", {"val": ("const", np.array(2.0, dtype=np.float32))}, [("sf", [], "fp32")]),
                        ("einsum", {"equation": ("var", "eq"), "values": [("var", "a"), ("var", "b")]}, [("attn", [2, 40, 1, 512], "fp16")]),
                        ("upsample_nearest_neighbor", {"x": ("var", "img"), "scale_factor_height": ("var", "sf"), "scale_factor_width": ("var", "sf")}, [("up", [1, 64, 64, 64], "fp16")]),
                    ],
                    "outputs": ["attn", "up"],
                })
            ])
        }
        if _USING_STUBS:
            mc._ensure_coreai()
            mc.ca._recorded.clear()
        with tempfile.TemporaryDirectory() as td:
            mc.build_coreai_from_ir(ir, Path(td) / "out.aimodel")
        if _USING_STUBS:
            ops = [name for name, _, _ in mc.ca._recorded]
            self.assertIn("batch_matmul", ops)
            interp = [args for name, args, _ in mc.ca._recorded if name == "interpolate"]
            self.assertEqual(len(interp), 1)
            self.assertEqual(interp[0][4], "nearest_neighbor")

    def test_pack_subbyte_lsb_roundtrip(self):
        rng = np.random.default_rng(7)
        for bits in (2, 4, 6):
            vals = rng.integers(0, 1 << bits, size=19, dtype=np.uint8)
            packed = mc._pack_subbyte_lsb(vals, bits)
            unpacked = []
            if bits == 4:
                for b in packed:
                    unpacked.append(int(b & 0xF))
                    unpacked.append(int((b >> 4) & 0xF))
            elif bits == 2:
                for b in packed:
                    for sh in (0, 2, 4, 6):
                        unpacked.append(int((b >> sh) & 0x3))
            else:
                for i in range(0, packed.size, 3):
                    v = int(packed[i]) | (int(packed[i + 1]) << 8) | (int(packed[i + 2]) << 16)
                    for sh in (0, 6, 12, 18):
                        unpacked.append((v >> sh) & 0x3F)
            np.testing.assert_array_equal(np.array(unpacked[:19], dtype=np.uint8), vals)

    def test_offload_large_embed_lut_pass(self):
        import struct

        vocab, hidden, group, num_pal = 32000, 12, 16, 64
        rng = np.random.default_rng(1)
        idx = rng.integers(0, num_pal, size=(vocab, hidden), dtype=np.uint8)
        lut = rng.standard_normal((vocab // group, 1, num_pal, 1)).astype(np.float16)

        def make_fn(seq):
            return {
                "inputs": [("input_ids", [1, seq], "int32")],
                "ops": [
                    ("const", {"val": ("const", idx)}, [("emb_idx", [vocab, hidden], "uint8")]),
                    ("const", {"val": ("const", lut)}, [("emb_lut", [vocab // group, 1, num_pal, 1], "fp16")]),
                    ("constexpr_lut_to_dense", {"indices": ("var", "emb_idx"), "lut": ("var", "emb_lut")}, [("emb_w", [vocab, hidden], "fp16")]),
                    ("const", {"val": ("const", np.array(0, dtype=np.int32))}, [("ax", [], "int32")]),
                    ("gather", {"x": ("var", "emb_w"), "indices": ("var", "input_ids"), "axis": ("var", "ax")}, [("emb_out", [1, seq, hidden], "fp16")]),
                    ("silu", {"x": ("var", "emb_out")}, [("y", [1, seq, hidden], "fp16")]),
                ],
                "outputs": ["y"],
            }

        ir = {"functions": OrderedDict([("decode", make_fn(1)), ("prefill", make_fn(4))])}
        rewritten, pair = mc._offload_large_embed_lut_pass(ir)
        self.assertIsNotNone(pair)
        for fn in ("decode", "prefill"):
            self.assertEqual(rewritten["functions"][fn]["inputs"][0][0], "hidden")
            ops = [ot for ot, _, _ in rewritten["functions"][fn]["ops"]]
            self.assertEqual(ops, ["silu"])

        with tempfile.TemporaryDirectory() as td:
            bin_p = Path(td) / "cpu_embed_lut.bin"
            meta = mc._write_cpu_embed_lut_bin(bin_p, pair[0], pair[1])
            raw = bin_p.read_bytes()
            magic, v, h, g, bits, lut_off, lut_bytes, idx_off, row_bytes = struct.unpack(
                "<8s8I", raw[:40]
            )
            self.assertEqual(magic, b"CALUT001")
            self.assertEqual((v, h, g, bits), (vocab, hidden, group, 6))
            self.assertEqual(row_bytes, 9)
            self.assertEqual(meta["idx_offset"], idx_off)
            lut_rt = np.frombuffer(raw[lut_off : lut_off + lut_bytes], dtype=np.float16).reshape(v // g, num_pal)
            tok = 12345
            row = np.frombuffer(raw[idx_off + tok * row_bytes : idx_off + (tok + 1) * row_bytes], dtype=np.uint8)
            got = []
            for i in range(0, row_bytes, 3):
                val = int(row[i]) | (int(row[i + 1]) << 8) | (int(row[i + 2]) << 16)
                for sh in (0, 6, 12, 18):
                    got.append(lut_rt[tok // g, (val >> sh) & 0x3F])
            expected = np.array([lut[tok // g, 0, idx[tok, c], 0] for c in range(hidden)], dtype=np.float16)
            np.testing.assert_array_equal(np.array(got[:hidden], dtype=np.float16), expected)

    def test_rewrite_last_pos_mask_pass(self):
        ir = {
            "functions": OrderedDict([
                ("prefill", {
                    "inputs": [
                        ("hidden", [1, 4096, 1, 1024], "fp16"),
                        ("last_pos", [1], "int32"),
                    ],
                    "ops": [
                        ("const", {"val": ("const", np.array(0, dtype=np.int32))}, [("zero", [], "int32")]),
                        ("cast", {"x": ("var", "last_pos"), "dtype": ("const", np.array("int16"))}, [("lp_i16", [1], "int16")]),
                        ("greater_equal", {"x": ("var", "lp_i16"), "y": ("var", "zero")}, [("ge", [1], "bool")]),
                        ("select", {"cond": ("var", "ge"), "a": ("var", "lp_i16"), "b": ("var", "zero")}, [("sel", [1], "int16")]),
                        ("const", {"val": ("const", np.array(3, dtype=np.int32))}, [("ax", [], "int32")]),
                        ("gather", {"x": ("var", "hidden"), "indices": ("var", "sel"), "axis": ("var", "ax")}, [("picked", [1, 4096, 1, 1], "fp16")]),
                        ("silu", {"x": ("var", "picked")}, [("out", [1, 4096, 1, 1], "fp16")]),
                    ],
                    "outputs": ["out"],
                })
            ])
        }
        rewritten = mc._rewrite_last_pos_mask_pass(ir)
        fd = rewritten["functions"]["prefill"]
        self.assertEqual(fd["inputs"][1], ("last_pos_mask", [1, 1, 1, 1024], "fp16"))
        ops = [ot for ot, _, _ in fd["ops"]]
        self.assertEqual(ops, ["mul", "reduce_sum", "silu"])
        if _USING_STUBS:
            mc._ensure_coreai()
            mc.ca._recorded.clear()
            with tempfile.TemporaryDirectory() as td:
                mc.build_coreai_from_ir(ir, Path(td) / "out.aimodel")
            rec_ops = [name for name, _, _ in mc.ca._recorded]
            self.assertIn("broadcasting_mul", rec_ops)
            self.assertIn("reduce_sum", rec_ops)


if __name__ == "__main__":
    unittest.main()
