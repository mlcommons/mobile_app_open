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
"""Unit tests for tflite_to_coreai helpers and NCHW layout propagation."""

import importlib
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


class _DummyValue:
    def __init__(self, op, *args, **kwargs):
        self.op = op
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
        self.arguments = [_DummyValue("arg", n) for n in input_names]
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
    """Install lightweight stubs for coreai, tflite, and flatbuffers if absent."""
    try:
        importlib.import_module("coreai.authoring")
        importlib.import_module("tflite")
        importlib.import_module("flatbuffers")
        return False
    except ImportError:
        pass

    coreai_mod = types.ModuleType("coreai")
    authoring = types.ModuleType("coreai.authoring")
    ops_mod = types.ModuleType("coreai.authoring._ops")
    ops_mod.unwrap_value = lambda v: v
    const_mod = types.ModuleType("coreai.authoring.constant")
    const_mod.constant = lambda arr: _DummyValue("const", arr)
    func_mod = types.ModuleType("coreai.authoring.func")
    func_mod.Value = object

    authoring.float32 = "f32"
    authoring.float16 = "f16"
    authoring.int32 = "i32"
    authoring.int8 = "i8"
    authoring.uint8 = "u8"
    authoring.Context = _DummyContext
    authoring.Module = _DummyModule
    authoring.TensorType = _DummyTensorType
    authoring.AIProgram = lambda mod: types.SimpleNamespace(save_asset=lambda p: None)
    authoring._ops = ops_mod
    authoring.constant = const_mod
    authoring.func = func_mod

    for fn in (
        "relu",
        "broadcasting_minimum",
        "broadcasting_maximum",
        "broadcasting_mul",
        "broadcasting_sub",
        "broadcasting_add",
        "quantize",
        "dequantize",
        "cast",
        "reshape",
        "transpose",
        "pad",
        "conv2d",
        "conv_transpose2d",
        "reduce_mean",
        "concat",
        "split",
        "interpolate",
        "argmax",
        "softmax",
        "exp",
        "slice_",
        "reduce_max",
        "argsort",
        "gather_along_axis",
        "gather_nd",
        "broadcasting_divide",
        "broadcasting_equal",
        "broadcasting_greater",
        "broadcasting_and",
        "broadcasting_where",
        "reduce_sum",
    ):
        setattr(authoring, fn, lambda *a, _fn=fn, **kw: _DummyValue(_fn, *a, **kw))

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

    tflite_mod = types.ModuleType("tflite")
    tflite_mod.TensorType = types.SimpleNamespace(
        FLOAT32=0, FLOAT16=1, INT32=2, UINT8=3, INT64=4, BOOL=6, INT16=7, INT8=9
    )
    tflite_mod.BuiltinOperator = types.SimpleNamespace(
        ADD=0,
        AVERAGE_POOL_2D=1,
        CONCATENATION=2,
        CONV_2D=3,
        DEPTHWISE_CONV_2D=4,
        ARG_MAX=5,
        MEAN=6,
        RELU=7,
        RESHAPE=8,
        RESIZE_BILINEAR=9,
        SPLIT=10,
        SOFTMAX=11,
        CUSTOM=12,
        DEPTH_TO_SPACE=13,
        GATHER=14,
        STRIDED_SLICE=15,
        PAD=16,
        FULLY_CONNECTED=17,
        CAST=18,
        MUL=19,
        SUB=20,
    )
    tflite_mod.ActivationFunctionType = types.SimpleNamespace(NONE=0, RELU=1, RELU6=3)
    tflite_mod.Padding = types.SimpleNamespace(SAME=0, VALID=1)
    class _ModelStub:
        @staticmethod
        def GetRootAsModel(buf, offset):
            return None

    tflite_mod.Model = _ModelStub
    tflite_mod.Tensor = object
    tflite_mod.SubGraph = object
    tflite_mod.Operator = object

    class _OptsBase:
        def Init(self, data, pos):
            self._d = data

    class _Pool2DOptions(_OptsBase):
        def FilterHeight(self):
            return self._d["kh"]

        def FilterWidth(self):
            return self._d["kw"]

        def StrideH(self):
            return self._d["sh"]

        def StrideW(self):
            return self._d["sw"]

        def Padding(self):
            return self._d["pad"]

        def FusedActivationFunction(self):
            return self._d.get("act", 0)

    class _ReducerOptions(_OptsBase):
        def KeepDims(self):
            return self._d["keep_dims"]

    class _ConcatenationOptions(_OptsBase):
        def Axis(self):
            return self._d["axis"]

        def FusedActivationFunction(self):
            return self._d.get("act", 0)

    class _SplitOptions(_OptsBase):
        def NumSplits(self):
            return self._d["num_splits"]

    class _ResizeBilinearOptions(_OptsBase):
        def AlignCorners(self):
            return self._d.get("align_corners", False)

    class _DepthToSpaceOptions(_OptsBase):
        def BlockSize(self):
            return self._d["block_size"]

    tflite_mod.Pool2DOptions = _Pool2DOptions
    tflite_mod.ReducerOptions = _ReducerOptions
    tflite_mod.ConcatenationOptions = _ConcatenationOptions
    tflite_mod.SplitOptions = _SplitOptions
    tflite_mod.ResizeBilinearOptions = _ResizeBilinearOptions
    tflite_mod.DepthToSpaceOptions = _DepthToSpaceOptions

    fb_mod = types.ModuleType("flatbuffers")
    fb_mod.flexbuffers = types.SimpleNamespace(Loads=lambda b: {})

    sys.modules["coreai"] = coreai_mod
    sys.modules["coreai.authoring"] = authoring
    sys.modules["coreai.authoring._ops"] = ops_mod
    sys.modules["coreai.authoring.constant"] = const_mod
    sys.modules["coreai.authoring.func"] = func_mod
    sys.modules["coreai._compiler"] = compiler_mod
    sys.modules["coreai._compiler.dialects"] = dialects_mod
    sys.modules["coreai._compiler.dialects.coreai"] = coreai_dialect
    sys.modules["coreai._compiler.ir"] = ir_mod
    sys.modules["tflite"] = tflite_mod
    sys.modules["flatbuffers"] = fb_mod
    return True


_USING_STUBS = _install_stubs()
import tflite_to_coreai as tc


class _FakeBuf:
    def __init__(self, arr):
        self._arr = arr

    def DataLength(self):
        return 0 if self._arr is None else self._arr.nbytes

    def DataAsNumpy(self):
        return np.frombuffer(self._arr.tobytes(), dtype=np.uint8)


class _FakeTensor:
    def __init__(self, tid, name, shape, ttype, arr=None):
        self._tid = tid
        self._name = name.encode("utf-8")
        self._shape = list(shape)
        self._ttype = ttype
        self._buf_arr = arr

    def Name(self):
        return self._name

    def Shape(self, i):
        return self._shape[i]

    def ShapeLength(self):
        return len(self._shape)

    def Type(self):
        return self._ttype

    def Buffer(self):
        return self._tid

    def Quantization(self):
        return None


class _FakeOp:
    def __init__(self, opcode_idx, inputs, outputs, options=None):
        self._opcode_idx = opcode_idx
        self._inputs = list(inputs)
        self._outputs = list(outputs)
        self._options = options or {}

    def OpcodeIndex(self):
        return self._opcode_idx

    def Inputs(self, i):
        return self._inputs[i]

    def InputsLength(self):
        return len(self._inputs)

    def Outputs(self, i):
        return self._outputs[i]

    def OutputsLength(self):
        return len(self._outputs)

    def BuiltinOptions(self):
        return types.SimpleNamespace(Bytes=self._options, Pos=0)

    def CustomOptionsAsNumpy(self):
        return np.frombuffer(b"{}", dtype=np.uint8)


class _FakeSubGraph:
    def __init__(self, tensors, ops, inputs, outputs):
        self._tensors = tensors
        self._ops = ops
        self._inputs = inputs
        self._outputs = outputs

    def Tensors(self, i):
        return self._tensors[i]

    def TensorsLength(self):
        return len(self._tensors)

    def Operators(self, i):
        return self._ops[i]

    def OperatorsLength(self):
        return len(self._ops)

    def Inputs(self, i):
        return self._inputs[i]

    def InputsLength(self):
        return len(self._inputs)

    def Outputs(self, i):
        return self._outputs[i]

    def OutputsLength(self):
        return len(self._outputs)


class _FakeModel:
    def __init__(self, opcode_ids, tensors, ops, inputs, outputs, custom_codes=None):
        codes = custom_codes or [None] * len(opcode_ids)
        self._opcodes = [
            types.SimpleNamespace(
                BuiltinCode=lambda _c=c: _c,
                CustomCode=lambda _cc=cc: (
                    _cc.encode("utf-8") if isinstance(_cc, str) else _cc
                ),
            )
            for c, cc in zip(opcode_ids, codes)
        ]
        self._sg = _FakeSubGraph(tensors, ops, inputs, outputs)
        self._bufs = [_FakeBuf(t._buf_arr) for t in tensors]

    def OperatorCodesLength(self):
        return len(self._opcodes)

    def OperatorCodes(self, i):
        return self._opcodes[i]

    def Subgraphs(self, i):
        return self._sg

    def Buffers(self, i):
        return self._bufs[i]


def _run_mock_convert(
    model, in_graph_nms=False, nhwc_output=False, capture_outputs=None
):
    """Run convert_tflite_to_coreai on a fake model while recording emitted ca.* calls."""
    recorded = []
    ca = tc.ca
    saved = {}
    for fn in (
        "relu",
        "broadcasting_minimum",
        "broadcasting_maximum",
        "broadcasting_mul",
        "broadcasting_sub",
        "broadcasting_add",
        "quantize",
        "dequantize",
        "cast",
        "reshape",
        "transpose",
        "pad",
        "conv2d",
        "conv_transpose2d",
        "reduce_mean",
        "concat",
        "split",
        "interpolate",
        "argmax",
        "softmax",
        "exp",
        "slice_",
        "reduce_max",
        "argsort",
        "gather_along_axis",
        "gather_nd",
        "broadcasting_divide",
        "broadcasting_equal",
        "broadcasting_greater",
        "broadcasting_and",
        "broadcasting_where",
        "reduce_sum",
    ):
        saved[fn] = getattr(ca, fn)

        def _make_recorder(name):
            def _rec(*args, **kwargs):
                val = _DummyValue(name, *args, **kwargs)
                recorded.append((name, args, kwargs, val))
                return val

            return _rec

        setattr(ca, fn, _make_recorder(fn))

    # Provide a split() that returns a list of values matching requested sizes.
    def _rec_split(x, sizes, axis):
        parts = [_DummyValue("split_part", i, axis) for i in range(len(sizes))]
        recorded.append(("split", (x, sizes, axis), {}, parts))
        return parts

    ca.split = _rec_split

    orig_set_outputs = _DummyGraphOp.set_outputs_spec_from_dict

    def _capture_set_outputs(self, out_dict):
        if capture_outputs is not None:
            capture_outputs.update(out_dict)
        return orig_set_outputs(self, out_dict)

    _DummyGraphOp.set_outputs_spec_from_dict = _capture_set_outputs

    with tempfile.TemporaryDirectory() as tmp:
        in_path = Path(tmp) / "in.tflite"
        out_path = Path(tmp) / "out.aimodel"
        in_path.write_bytes(b"fake")
        with patch.object(tc.tflite.Model, "GetRootAsModel", return_value=model):
            try:
                tc.convert_tflite_to_coreai(
                    in_path,
                    out_path,
                    symmetric_w8a8=False,
                    batch_size=1,
                    in_graph_nms=in_graph_nms,
                    nhwc_output=nhwc_output,
                )
            finally:
                _DummyGraphOp.set_outputs_spec_from_dict = orig_set_outputs
                for fn, orig in saved.items():
                    setattr(ca, fn, orig)
    return recorded


class TestHelpers(unittest.TestCase):
    def test_same_padding(self):
        self.assertEqual(tc._same_padding(8, 8, 3, 3, 1, 1, 1, 1), (1, 1, 1, 1))
        self.assertEqual(tc._same_padding(7, 7, 3, 3, 2, 2, 1, 1), (1, 1, 1, 1))
        self.assertEqual(tc._same_padding(8, 8, 3, 3, 2, 2, 1, 1), (0, 1, 0, 1))

    def test_symmetric_scale(self):
        q_i8 = {
            "scales": np.array([0.5], dtype=np.float32),
            "zps": np.array([0], dtype=np.int64),
            "ttype": tc.tflite.TensorType.INT8,
        }
        self.assertAlmostEqual(tc._symmetric_scale(q_i8), 64.0 / 127.0, places=6)

        q_u8 = {
            "scales": np.array([1.0], dtype=np.float32),
            "zps": np.array([0], dtype=np.int64),
            "ttype": tc.tflite.TensorType.UINT8,
        }
        self.assertAlmostEqual(tc._symmetric_scale(q_u8), 255.0 / 127.0, places=6)

    def test_nhwc_to_nchw_shape(self):
        self.assertEqual(tc._nhwc_to_nchw_shape([1, 4, 5, 3]), (1, 3, 4, 5))
        self.assertEqual(tc._nhwc_to_nchw_shape([1, 10]), (1, 10))

    def test_normalize_axis(self):
        self.assertEqual(tc._normalize_axis(-1, 4), 3)
        self.assertEqual(tc._normalize_axis(-2, 4), 2)
        self.assertEqual(tc._normalize_axis(1, 4), 1)
        self.assertEqual(tc._normalize_axis(3, 4), 3)


@unittest.skipUnless(_USING_STUBS, "layout mocking tests use stubbed coreai/tflite")
class TestLayoutPropagation(unittest.TestCase):
    def test_resize_bilinear_to_concat_positive_and_negative_channel_axis(self):
        BO = tc.tflite.BuiltinOperator
        F16 = tc.tflite.TensorType.FLOAT16
        for axis in (3, -1):
            tensors = [
                _FakeTensor(0, "in", [1, 4, 4, 8], F16),
                _FakeTensor(1, "size", [2], tc.tflite.TensorType.INT32, np.array([8, 8], np.int32)),
                _FakeTensor(2, "up", [1, 8, 8, 8], F16),
                _FakeTensor(3, "skip", [1, 8, 8, 8], F16),
                _FakeTensor(4, "out", [1, 8, 8, 16], F16),
            ]
            ops = [
                _FakeOp(0, [0, 1], [2], {"align_corners": False}),
                _FakeOp(1, [2, 3], [4], {"axis": axis}),
            ]
            model = _FakeModel([BO.RESIZE_BILINEAR, BO.CONCATENATION], tensors, ops, [0, 3], [4])
            recorded = _run_mock_convert(model)
            concats = [args for name, args, _, _ in recorded if name == "concat"]
            self.assertEqual(len(concats), 1)
            self.assertEqual(concats[0][0], 1, f"axis={axis} should map to NCHW channel axis 1")

    def test_average_pool_to_reshape_transposes_nchw_to_nhwc(self):
        BO = tc.tflite.BuiltinOperator
        F16 = tc.tflite.TensorType.FLOAT16
        tensors = [
            _FakeTensor(0, "in", [1, 4, 4, 3], F16),
            _FakeTensor(1, "pool", [1, 2, 2, 3], F16),
            _FakeTensor(2, "flat", [1, 12], F16),
        ]
        ops = [
            _FakeOp(0, [0], [1], {"kh": 2, "kw": 2, "sh": 2, "sw": 2, "pad": tc.tflite.Padding.VALID}),
            _FakeOp(1, [1], [2]),
        ]
        model = _FakeModel([BO.AVERAGE_POOL_2D, BO.RESHAPE], tensors, ops, [0], [2])
        recorded = _run_mock_convert(model)
        transposes = [
            list(args[1]) for name, args, _, _ in recorded if name == "transpose"
        ]
        self.assertIn([0, 2, 3, 1], transposes)

    def test_split_negative_axis_remaps_and_propagates_nchw(self):
        BO = tc.tflite.BuiltinOperator
        F16 = tc.tflite.TensorType.FLOAT16
        tensors = [
            _FakeTensor(0, "axis", [1], tc.tflite.TensorType.INT32, np.array([-1], np.int32)),
            _FakeTensor(1, "in", [1, 4, 4, 6], F16),
            _FakeTensor(2, "p0", [1, 4, 4, 3], F16),
            _FakeTensor(3, "p1", [1, 4, 4, 3], F16),
            _FakeTensor(4, "out", [1, 4, 4, 6], F16),
        ]
        ops = [
            _FakeOp(0, [0, 1], [2, 3], {"num_splits": 2}),
            _FakeOp(1, [2, 3], [4], {"axis": -1}),
        ]
        model = _FakeModel([BO.SPLIT, BO.CONCATENATION], tensors, ops, [1], [4])
        recorded = _run_mock_convert(model)
        splits = [args for name, args, _, _ in recorded if name == "split"]
        self.assertEqual(len(splits), 1)
        self.assertEqual(splits[0][2], 1)
        concats = [args for name, args, _, _ in recorded if name == "concat"]
        self.assertEqual(len(concats), 1)
        self.assertEqual(concats[0][0], 1)

    def test_mean_keep_dims_nchw_propagation(self):
        BO = tc.tflite.BuiltinOperator
        F16 = tc.tflite.TensorType.FLOAT16
        for keep_dims, expect_transpose in ((True, True), (False, False)):
            out_shape = [1, 1, 1, 3] if keep_dims else [1, 3]
            tensors = [
                _FakeTensor(0, "in", [1, 4, 4, 3], F16),
                _FakeTensor(1, "axes", [2], tc.tflite.TensorType.INT32, np.array([1, 2], np.int32)),
                _FakeTensor(2, "mean_out", out_shape, F16),
            ]
            ops = [_FakeOp(0, [0, 1], [2], {"keep_dims": keep_dims})]
            model = _FakeModel([BO.MEAN], tensors, ops, [0], [2])
            recorded = _run_mock_convert(model)
            transposes = [
                list(args[1]) for name, args, _, _ in recorded if name == "transpose"
            ]
            if expect_transpose:
                self.assertIn([0, 2, 3, 1], transposes)
            else:
                self.assertNotIn([0, 2, 3, 1], transposes)

    def test_relu_preserves_nchw(self):
        BO = tc.tflite.BuiltinOperator
        F16 = tc.tflite.TensorType.FLOAT16
        tensors = [
            _FakeTensor(0, "in", [1, 4, 4, 3], F16),
            _FakeTensor(1, "relu_out", [1, 4, 4, 3], F16),
        ]
        ops = [_FakeOp(0, [0], [1])]
        model = _FakeModel([BO.RELU], tensors, ops, [0], [1])
        recorded = _run_mock_convert(model)
        transposes = [
            list(args[1]) for name, args, _, _ in recorded if name == "transpose"
        ]
        self.assertIn([0, 2, 3, 1], transposes)


class TestQuantAxis(unittest.TestCase):
    def test_pick_quant_axis_selects_non_unit_axis(self):
        def _val(shape):
            v = _DummyValue("v")
            v.type = types.SimpleNamespace(shape=shape)
            return v

        self.assertEqual(tc._pick_quant_axis(_val((1, 32, 64, 64))), (1, 32))
        self.assertEqual(tc._pick_quant_axis(_val((16, 64, 12, 12))), (1, 64))
        self.assertEqual(
            tc._pick_quant_axis(_val((1, 1080, 1920, 3)), prefer_last=True),
            (3, 3),
        )
        self.assertEqual(tc._pick_quant_axis(_val((1, 1000))), (1, 1000))
        self.assertEqual(tc._pick_quant_axis(_val((1, 384, 512))), (2, 512))
        self.assertEqual(tc._pick_quant_axis(_val((1, 1))), (0, 1))
        self.assertEqual(tc._pick_quant_axis(_DummyValue("no_type")), (0, 1))

    def test_emit_sym_qdq_uses_channel_axis_for_4d_nchw(self):
        val = _DummyValue("act")
        val.type = types.SimpleNamespace(shape=(1, 16, 8, 8))
        qinfo = {
            "scales": np.array([0.05], dtype=np.float32),
            "zps": np.array([0], dtype=np.int64),
            "qdim": 0,
            "ttype": tc.tflite.TensorType.INT8,
        }
        calls = []

        def _rec(name):
            def _fn(*args):
                calls.append((name, args))
                return _DummyValue(name, *args)

            return _fn

        with (
            patch.object(tc.ca, "quantize", side_effect=_rec("quantize")),
            patch.object(tc.ca, "dequantize", side_effect=_rec("dequantize")),
        ):
            tc._emit_sym_qdq(val, qinfo)

        self.assertEqual(len(calls), 2)
        for name, (_, scales, zp_s, zp_f, axis) in calls:
            self.assertEqual(axis, 1, f"{name} should use channel axis 1")
            self.assertEqual(scales.shape, (16,))
            self.assertEqual(zp_s.shape, (16,))
            self.assertEqual(zp_f.shape, (16,))

    def test_quantize_output_uses_last_non_unit_axis(self):
        calls = []

        def _rec_quant(*args):
            calls.append(args)
            return _DummyValue("quantize", *args)

        qinfo_u8 = {
            "scales": np.array([0.1], dtype=np.float32),
            "zps": np.array([128], dtype=np.int64),
            "qdim": 0,
            "ttype": tc.tflite.TensorType.UINT8,
        }
        qinfo_i8 = {
            "scales": np.array([0.1], dtype=np.float32),
            "zps": np.array([-12], dtype=np.int64),
            "qdim": 0,
            "ttype": tc.tflite.TensorType.INT8,
        }

        val_nhwc = _DummyValue("out_nhwc")
        val_nhwc.type = types.SimpleNamespace(shape=(1, 1080, 1920, 3))
        val_2d = _DummyValue("out_2d")
        val_2d.type = types.SimpleNamespace(shape=(1, 1000))

        with patch.object(tc.ca, "quantize", side_effect=_rec_quant):
            tc._quantize_output(val_nhwc, qinfo_u8, tc.tflite.TensorType.UINT8)
            tc._quantize_output(val_2d, qinfo_i8, tc.tflite.TensorType.INT8)

        self.assertEqual(len(calls), 2)
        _, s_nhwc, z_nhwc, zf_nhwc, ax_nhwc = calls[0]
        self.assertEqual(ax_nhwc, 3)
        self.assertEqual(s_nhwc.shape, (3,))
        self.assertEqual(z_nhwc.shape, (3,))
        self.assertEqual(z_nhwc.dtype, np.uint8)
        self.assertEqual(zf_nhwc.shape, (3,))

        _, s_2d, z_2d, zf_2d, ax_2d = calls[1]
        self.assertEqual(ax_2d, 1)
        self.assertEqual(s_2d.shape, (1000,))
        self.assertEqual(z_2d.shape, (1000,))
        self.assertEqual(z_2d.dtype, np.int8)
        self.assertEqual(zf_2d.shape, (1000,))

    def test_emit_sym_qdq_skips_non_4d_tensors(self):
        qinfo = {
            "scales": np.array([0.05], dtype=np.float32),
            "zps": np.array([0], dtype=np.int64),
            "qdim": 0,
            "ttype": tc.tflite.TensorType.INT8,
        }
        calls = []

        def _rec(name):
            def _fn(*args):
                calls.append(name)
                return _DummyValue(name, *args)

            return _fn

        val_3d = _DummyValue("act_3d")
        val_3d.type = types.SimpleNamespace(shape=(1, 384, 128))
        val_2d = _DummyValue("act_2d")
        val_2d.type = types.SimpleNamespace(shape=(384, 128))
        val_4d = _DummyValue("act_4d")
        val_4d.type = types.SimpleNamespace(shape=(1, 128, 1, 384))
        val_sq = _DummyValue("act_sq")
        val_sq.type = types.SimpleNamespace(shape=(1, 4, 384, 384))

        with (
            patch.object(tc.ca, "quantize", side_effect=_rec("quantize")),
            patch.object(tc.ca, "dequantize", side_effect=_rec("dequantize")),
        ):
            self.assertIs(tc._emit_sym_qdq(val_3d, qinfo), val_3d)
            self.assertIs(tc._emit_sym_qdq(val_2d, qinfo), val_2d)
            self.assertIs(
                tc._emit_sym_qdq(val_sq, qinfo, skip_square_4d=True), val_sq
            )
            self.assertEqual(calls, [])
            tc._emit_sym_qdq(val_4d, qinfo, skip_square_4d=True)
            self.assertEqual(calls, ["quantize", "dequantize"])
            calls.clear()
            tc._emit_sym_qdq(val_sq, qinfo, skip_square_4d=False)
            self.assertEqual(calls, ["quantize", "dequantize"])


class TestDetectionPostProcess(unittest.TestCase):
    def _make_model(self):
        BO = tc.tflite.BuiltinOperator
        F32 = tc.tflite.TensorType.FLOAT32
        anchors = np.zeros((4, 4), dtype=np.float32)
        tensors = [
            _FakeTensor(0, "boxes_raw", [1, 4, 4], F32),
            _FakeTensor(1, "scores_raw", [1, 4, 3], F32),
            _FakeTensor(2, "anchors", [4, 4], F32, anchors),
            _FakeTensor(3, "out_boxes", [1, 10, 4], F32),
            _FakeTensor(4, "out_classes", [1, 10], F32),
            _FakeTensor(5, "out_scores", [1, 10], F32),
            _FakeTensor(6, "out_count", [1], F32),
        ]
        ops = [_FakeOp(0, [0, 1, 2], [3, 4, 5, 6])]
        return _FakeModel(
            [BO.CUSTOM],
            tensors,
            ops,
            [0, 1],
            [3, 4, 5, 6],
            custom_codes=["TFLite_Detection_PostProcess"],
        )

    def test_default_emits_three_outputs_without_argsort(self):
        outputs = {}
        recorded = _run_mock_convert(
            self._make_model(), in_graph_nms=False, capture_outputs=outputs
        )
        self.assertEqual(list(outputs.keys()), ["output_0", "output_1", "output_2"])
        self.assertNotIn("argsort", [name for name, _, _, _ in recorded])

    def test_in_graph_nms_emits_four_outputs_with_argsort(self):
        outputs = {}
        recorded = _run_mock_convert(
            self._make_model(), in_graph_nms=True, capture_outputs=outputs
        )
        self.assertEqual(
            list(outputs.keys()), ["output_0", "output_1", "output_2", "output_3"]
        )
        self.assertIn("argsort", [name for name, _, _, _ in recorded])


class TestAneMemoryWorkarounds(unittest.TestCase):
    def _make_depth_to_space_model(self):
        BO = tc.tflite.BuiltinOperator
        I8 = tc.tflite.TensorType.INT8
        tensors = [
            _FakeTensor(0, "in", [1, 4, 6, 12], I8),
            _FakeTensor(1, "out", [1, 8, 12, 3], I8),
        ]
        ops = [_FakeOp(0, [0], [1], {"block_size": 2})]
        return _FakeModel([BO.DEPTH_TO_SPACE], tensors, ops, [0], [1])

    def test_depth_to_space_output_defaults_to_nchw(self):
        recorded = _run_mock_convert(self._make_depth_to_space_model())
        convt_calls = [
            args for name, args, _, _ in recorded if name == "conv_transpose2d"
        ]
        self.assertEqual(len(convt_calls), 1)
        w_const = convt_calls[0][1]
        self.assertEqual(w_const.op, "const")
        w_arr = w_const.args[0]
        self.assertEqual(w_arr.shape, (12, 3, 2, 2))
        self.assertEqual(w_arr.dtype, np.float16)
        self.assertTrue(np.array_equal(np.unique(w_arr), np.array([0.0, 1.0], dtype=np.float16)))
        self.assertEqual(list(convt_calls[0][2]), [2, 2])
        transposes = [
            list(args[1]) for name, args, _, _ in recorded if name == "transpose"
        ]
        self.assertNotIn([0, 3, 4, 1, 5, 2], transposes)
        self.assertNotIn([0, 4, 1, 5, 2, 3], transposes)
        self.assertNotIn([0, 2, 3, 1], transposes)

    def test_depth_to_space_output_nhwc_flag(self):
        recorded = _run_mock_convert(
            self._make_depth_to_space_model(), nhwc_output=True
        )
        transposes = [
            list(args[1]) for name, args, _, _ in recorded if name == "transpose"
        ]
        self.assertIn([0, 4, 1, 5, 2, 3], transposes)
        self.assertNotIn([0, 2, 3, 1], transposes)

    def test_argmax_nchw_graph_output_uses_pure_ane_uint8(self):
        BO = tc.tflite.BuiltinOperator
        F16 = tc.tflite.TensorType.FLOAT16
        I32 = tc.tflite.TensorType.INT32
        tensors = [
            _FakeTensor(0, "in", [1, 8, 8, 31], F16),
            _FakeTensor(1, "axis", [1], I32, np.array([3], dtype=np.int32)),
            _FakeTensor(2, "out", [1, 8, 8], I32),
        ]
        ops = [_FakeOp(0, [0, 1], [2])]
        model = _FakeModel([BO.ARG_MAX], tensors, ops, [0], [2])
        outputs = {}
        recorded = _run_mock_convert(model, capture_outputs=outputs)
        op_names = [name for name, _, _, _ in recorded]
        self.assertNotIn("argmax", op_names)
        self.assertIn("reduce_max", op_names)
        self.assertIn("broadcasting_equal", op_names)
        quant_calls = [
            args for name, args, _, _ in recorded if name == "quantize"
        ]
        self.assertEqual(len(quant_calls), 1)
        self.assertEqual(quant_calls[0][2].dtype, np.uint8)
        self.assertEqual(outputs["output"].op, "quantize")


class TestCpuEmbeddingsExport(unittest.TestCase):
    def test_write_cpu_embeddings_bin_format(self):
        import struct

        word = np.arange(8, dtype=np.float16).reshape(4, 2)
        seg_pos = (np.arange(24, dtype=np.float16) * np.float16(0.5)).reshape(2, 3, 4)
        emb_info = {
            "vocab_size": 4,
            "word_dim": 2,
            "num_segments": 2,
            "hidden_dim": 3,
            "seq_len": 4,
            "trigram_order": [1, 0, -1],
            "mask_add_scale": -6.0,
            "word_emb_fp16": word,
            "seg_pos_cf_fp16": seg_pos,
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "cpu_embeddings.bin"
            tc._write_cpu_embeddings_bin(out_path, emb_info)
            raw = out_path.read_bytes()
        self.assertEqual(len(raw), 64 + (word.size + seg_pos.size) * 2)
        magic, ver, v, d, s, h, l, o0, o1, o2, res0, scale = struct.unpack(
            "<8s6I3bBf24x", raw[:64]
        )
        self.assertEqual(magic, b"CAEMB001")
        self.assertEqual((ver, v, d, s, h, l), (1, 4, 2, 2, 3, 4))
        self.assertEqual((o0, o1, o2, res0), (1, 0, -1, 0))
        self.assertAlmostEqual(scale, -6.0, places=5)
        got_word = np.frombuffer(raw[64 : 64 + word.size * 2], dtype="<f2").reshape(4, 2)
        got_sp = np.frombuffer(raw[64 + word.size * 2 :], dtype="<f2").reshape(2, 3, 4)
        np.testing.assert_array_equal(got_word, word)
        np.testing.assert_array_equal(got_sp, seg_pos)

    def test_detect_cpu_embeddings_returns_none_for_non_mobilebert(self):
        BO = tc.tflite.BuiltinOperator
        I8 = tc.tflite.TensorType.INT8
        tensors = [
            _FakeTensor(0, "in", [1, 4, 6, 12], I8),
            _FakeTensor(1, "out", [1, 8, 12, 3], I8),
        ]
        ops = [_FakeOp(0, [0], [1], {"block_size": 2})]
        model = _FakeModel([BO.DEPTH_TO_SPACE], tensors, ops, [0], [1])
        sg = model.Subgraphs(0)
        res = tc._detect_mobilebert_cpu_embeddings(
            model, sg, ["DEPTH_TO_SPACE"], [0], {0: [1, 4, 6, 12], 1: [1, 8, 12, 3]}, {1: 0}, {0: [0]}, 1
        )
        self.assertIsNone(res)

    def test_detect_cpu_embeddings_matches_synthetic_mobilebert(self):
        BO = tc.tflite.BuiltinOperator
        I32 = tc.tflite.TensorType.INT32
        F32 = tc.tflite.TensorType.FLOAT32
        V, D, S, H, L = 8, 2, 2, 4, 3
        word = np.arange(V * D, dtype=np.float32).reshape(V, D)
        seg = np.ones((S, H), dtype=np.float32) * np.array([[1.0], [2.0]], dtype=np.float32)
        pos = np.arange(L * H, dtype=np.float32).reshape(1, L, H) * 0.25
        fc_w = np.zeros((H, 3 * D), dtype=np.float32)
        ones = np.ones((1, L, 1), dtype=np.float32)
        pad_next = np.array([[0, 0], [0, 1], [0, 0]], dtype=np.int32)
        pad_prev = np.array([[0, 0], [1, 0], [0, 0]], dtype=np.int32)
        one = np.array(1.0, dtype=np.float32)
        neg6 = np.array(-6.0, dtype=np.float32)

        tensors = [
            _FakeTensor(0, "input_ids", [1, L], I32),
            _FakeTensor(1, "input_mask", [1, L], I32),
            _FakeTensor(2, "segment_ids", [1, L], I32),
            _FakeTensor(3, "word_emb", [V, D], F32, word),
            _FakeTensor(4, "seg_emb", [S, H], F32, seg),
            _FakeTensor(5, "pos_emb", [1, L, H], F32, pos),
            _FakeTensor(6, "fc_w", [H, 3 * D], F32, fc_w),
            _FakeTensor(7, "ones", [1, L, 1], F32, ones),
            _FakeTensor(8, "pad_next", [3, 2], I32, pad_next),
            _FakeTensor(9, "pad_prev", [3, 2], I32, pad_prev),
            _FakeTensor(10, "one", [], F32, one),
            _FakeTensor(11, "neg6", [], F32, neg6),
            _FakeTensor(12, "ids_r", [1, L, 1], I32),
            _FakeTensor(13, "w_g", [1, L, 1, D], F32),
            _FakeTensor(14, "w_cur", [1, L, D], F32),
            _FakeTensor(15, "ss_n", [1, L - 1, D], F32),
            _FakeTensor(16, "w_next", [1, L, D], F32),
            _FakeTensor(17, "ss_p", [1, L - 1, D], F32),
            _FakeTensor(18, "w_prev", [1, L, D], F32),
            _FakeTensor(19, "tri_cat", [1, L, 3 * D], F32),
            _FakeTensor(20, "tri_2d", [L, 3 * D], F32),
            _FakeTensor(21, "proj", [L, H], F32),
            _FakeTensor(22, "proj_3d", [1, L, H], F32),
            _FakeTensor(23, "m_cast", [1, L], F32),
            _FakeTensor(24, "m_r1", [1, 1, L], F32),
            _FakeTensor(25, "m_mul", [1, L, L], F32),
            _FakeTensor(26, "mask_mul", [1, 1, L, L], F32),
            _FakeTensor(27, "mask_sub", [1, 1, L, L], F32),
            _FakeTensor(28, "mask_add", [1, 1, L, L], F32),
            _FakeTensor(29, "seg_g", [1, L, H], F32),
            _FakeTensor(30, "add1", [1, L, H], F32),
            _FakeTensor(31, "add2", [1, L, H], F32),
            _FakeTensor(32, "attn_s", [1, 1, L, L], F32),
            _FakeTensor(33, "attn_m", [1, 1, L, L], F32),
            _FakeTensor(34, "attn_a", [1, 1, L, L], F32),
        ]
        opcode_names = [
            "RESHAPE",
            "GATHER",
            "STRIDED_SLICE",
            "PAD",
            "CONCATENATION",
            "FULLY_CONNECTED",
            "CAST",
            "MUL",
            "SUB",
            "ADD",
        ]
        bo_codes = [getattr(BO, n) for n in opcode_names]
        ops = [
            _FakeOp(0, [0], [12]),            # 0 RESHAPE ids
            _FakeOp(1, [3, 12], [13]),        # 1 GATHER word
            _FakeOp(0, [13], [14]),           # 2 RESHAPE cur
            _FakeOp(2, [14], [15]),           # 3 STRIDED_SLICE next
            _FakeOp(3, [15, 8], [16]),        # 4 PAD next
            _FakeOp(2, [14], [17]),           # 5 STRIDED_SLICE prev
            _FakeOp(3, [17, 9], [18]),        # 6 PAD prev
            _FakeOp(4, [16, 14, 18], [19]),   # 7 CONCAT [next, cur, prev]
            _FakeOp(0, [19], [20]),           # 8 RESHAPE tri_2d
            _FakeOp(5, [20, 6], [21]),        # 9 FC
            _FakeOp(0, [21], [22]),           # 10 RESHAPE proj_3d
            _FakeOp(6, [1], [23]),            # 11 CAST mask
            _FakeOp(0, [23], [24]),           # 12 RESHAPE m_r1
            _FakeOp(7, [24, 7], [25]),        # 13 MUL ones
            _FakeOp(0, [25], [26]),           # 14 RESHAPE mask_mul
            _FakeOp(8, [10, 26], [27]),       # 15 SUB(1, mask_mul)
            _FakeOp(7, [27, 11], [28]),       # 16 MUL(sub, -6)
            _FakeOp(1, [4, 2], [29]),         # 17 GATHER seg
            _FakeOp(9, [22, 29], [30]),       # 18 ADD(proj, seg)
            _FakeOp(9, [30, 5], [31]),        # 19 ADD(add1, pos)
            _FakeOp(7, [32, 26], [33]),       # 20 attn MUL mask_mul
            _FakeOp(9, [33, 28], [34]),       # 21 attn ADD mask_add
        ]
        model = _FakeModel(bo_codes, tensors, ops, [0, 1, 2], [31, 34])
        sg = model.Subgraphs(0)
        shapes = {
            i: [sg.Tensors(i).Shape(j) for j in range(sg.Tensors(i).ShapeLength())]
            for i in range(len(tensors))
        }
        opcodes = opcode_names
        prod_op = {}
        consumers = {}
        for oi, op in enumerate(ops):
            for k in range(op.OutputsLength()):
                prod_op[op.Outputs(k)] = oi
            for k in range(op.InputsLength()):
                consumers.setdefault(op.Inputs(k), []).append(oi)
        info = tc._detect_mobilebert_cpu_embeddings(
            model, sg, opcodes, [0, 1, 2], shapes, prod_op, consumers, 1
        )
        self.assertIsNotNone(info)
        self.assertEqual(info["trigram_order"], [1, 0, -1])
        self.assertEqual(info["trigram_tid"], 20)
        self.assertEqual(info["seg_tid"], 29)
        self.assertEqual(info["mask_mul_tid"], 26)
        self.assertEqual(info["mask_add_tid"], 28)
        self.assertEqual(info["add2_op"], 19)
        self.assertAlmostEqual(info["mask_add_scale"], -6.0, places=5)
        expected_sp = (seg[:, :, None] + pos.reshape(L, H).T[None, :, :]).astype(np.float16)
        np.testing.assert_array_equal(info["seg_pos_cf_fp16"], expected_sp)


if __name__ == "__main__":
    unittest.main()
