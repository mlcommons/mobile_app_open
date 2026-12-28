#!/usr/bin/env python3
"""Convert a quantized INT8/UINT8 TFLite model directly to an Apple CoreAI .aimodel.

Does not depend on ai_edge_litert or TensorFlow; uses only the lightweight
`tflite` FlatBuffer parser and Apple's `coreai.authoring` API.
"""

import argparse
from collections import OrderedDict
from pathlib import Path
import shutil
import struct

import coreai.authoring as ca
from coreai.authoring import _ops
from coreai._compiler.dialects import coreai as coreai_dialect
from coreai._compiler.ir import Location
from flatbuffers import flexbuffers
import numpy as np
import tflite

_TFLITE_DTYPE = {
    tflite.TensorType.FLOAT32: np.float32,
    tflite.TensorType.FLOAT16: np.float16,
    tflite.TensorType.INT32: np.int32,
    tflite.TensorType.UINT8: np.uint8,
    tflite.TensorType.INT64: np.int64,
    tflite.TensorType.BOOL: np.bool_,
    tflite.TensorType.INT16: np.int16,
    tflite.TensorType.INT8: np.int8,
}

_CA_DTYPE = {
    tflite.TensorType.FLOAT32: ca.float32,
    tflite.TensorType.FLOAT16: ca.float16,
    tflite.TensorType.INT32: ca.int32,
    tflite.TensorType.INT8: ca.int8,
    tflite.TensorType.UINT8: ca.uint8,
}

_BUILTIN_OP_NAMES = {
    getattr(tflite.BuiltinOperator, k): k
    for k in dir(tflite.BuiltinOperator)
    if not k.startswith("_")
}

_NHWC_TO_NCHW_AXIS = {0: 0, 1: 2, 2: 3, 3: 1}


def _normalize_axis(axis: int, rank: int) -> int:
    return axis + rank if axis < 0 else axis


def _get_tensor_quant(tensor: tflite.Tensor) -> dict | None:
    q = tensor.Quantization()
    if q is None or q.ScaleLength() == 0:
        return None
    scales = np.array([q.Scale(i) for i in range(q.ScaleLength())], dtype=np.float32)
    zps = np.array([q.ZeroPoint(i) for i in range(q.ZeroPointLength())], dtype=np.int64)
    if len(zps) == 0:
        zps = np.zeros_like(scales, dtype=np.int64)
    return {
        "scales": scales,
        "zps": zps,
        "qdim": q.QuantizedDimension(),
        "ttype": tensor.Type(),
    }


def _symmetric_scale(qinfo: dict) -> float:
    scale = float(qinfo["scales"][0])
    zp = int(qinfo["zps"][0])
    if qinfo["ttype"] == tflite.TensorType.UINT8:
        qmin, qmax = 0, 255
    else:
        qmin, qmax = -128, 127
    min_f = (qmin - zp) * scale
    max_f = (qmax - zp) * scale
    return max(abs(min_f), abs(max_f), 1e-12) / 127.0


def _get_buffer_array(model: tflite.Model, tensor: tflite.Tensor) -> np.ndarray | None:
    buf = model.Buffers(tensor.Buffer())
    if buf is None or buf.DataLength() == 0:
        return None
    raw = buf.DataAsNumpy()
    dtype = _TFLITE_DTYPE[tensor.Type()]
    arr = np.frombuffer(raw.tobytes(), dtype=dtype)
    shape = [tensor.Shape(i) for i in range(tensor.ShapeLength())]
    return arr.reshape(shape) if shape else arr.reshape(())


def _nhwc_to_nchw_shape(shape: list[int]) -> tuple[int, ...]:
    if len(shape) == 4:
        return (shape[0], shape[3], shape[1], shape[2])
    return tuple(shape)


def _same_padding(
    in_h: int, in_w: int, k_h: int, k_w: int, s_h: int, s_w: int, d_h: int, d_w: int
) -> tuple[int, int, int, int]:
    out_h = (in_h + s_h - 1) // s_h
    out_w = (in_w + s_w - 1) // s_w
    eff_kh = d_h * (k_h - 1) + 1
    eff_kw = d_w * (k_w - 1) + 1
    pad_h = max(0, (out_h - 1) * s_h + eff_kh - in_h)
    pad_w = max(0, (out_w - 1) * s_w + eff_kw - in_w)
    return pad_h // 2, pad_h - pad_h // 2, pad_w // 2, pad_w - pad_w // 2


def _apply_activation(val: ca.func.Value, act_code: int) -> ca.func.Value:
    if act_code == tflite.ActivationFunctionType.NONE:
        return val
    if act_code == tflite.ActivationFunctionType.RELU:
        return ca.relu(val)
    if act_code == tflite.ActivationFunctionType.RELU6:
        return ca.broadcasting_minimum(ca.relu(val), np.array(6.0, dtype=np.float16))
    raise NotImplementedError(f"Unsupported fused activation: {act_code}")


def _clamp_to_quant_range(val_fp16: ca.func.Value, qinfo: dict | None) -> ca.func.Value:
    if qinfo is None or qinfo["ttype"] != tflite.TensorType.UINT8:
        return val_fp16
    s = float(qinfo["scales"][0])
    z = int(qinfo["zps"][0])
    lo = np.array((0 - z) * s, dtype=np.float16)
    hi = np.array((255 - z) * s, dtype=np.float16)
    return ca.broadcasting_minimum(ca.broadcasting_maximum(val_fp16, lo), hi)


def _pick_quant_axis(
    val: ca.func.Value, prefer_last: bool = False
) -> tuple[int, int]:
    val_type = getattr(val, "type", None)
    shape = getattr(val_type, "shape", None)
    if not shape:
        return 0, 1
    dims = [int(d) for d in shape]
    if not prefer_last and len(dims) == 4 and dims[1] > 1:
        return 1, dims[1]
    for ax in range(len(dims) - 1, -1, -1):
        if dims[ax] > 1:
            return ax, dims[ax]
    return 0, dims[0]


def _emit_sym_qdq(
    val_fp16: ca.func.Value, qinfo: dict | None, skip_square_4d: bool = False
) -> ca.func.Value:
    if qinfo is None:
        return val_fp16
    shape = getattr(getattr(val_fp16, "type", None), "shape", None)
    if shape is not None:
        if len(shape) != 4:
            # CoreAI 27.3 rejects non-4D symmetric Q/DQ with anec.gain_offset_control
            # inference failures, pushing MobileBERT's 24 layers to GPU.
            return _clamp_to_quant_range(val_fp16, qinfo)
        if skip_square_4d and shape[2] == shape[3] and shape[2] > 1:
            # Keep non-vision square 4D attention score/mask/softmax matrices in FP16.
            return _clamp_to_quant_range(val_fp16, qinfo)
    val_fp16 = _clamp_to_quant_range(val_fp16, qinfo)
    ax, dim = _pick_quant_axis(val_fp16, prefer_last=False)
    sym_s = np.full((dim,), _symmetric_scale(qinfo), dtype=np.float16)
    zp_i8 = np.zeros((dim,), dtype=np.int8)
    zp_f16 = np.zeros((dim,), dtype=np.float16)
    q = ca.quantize(val_fp16, sym_s, zp_i8, zp_f16, ax)
    return ca.dequantize(q, sym_s, zp_i8, zp_f16, ax)


def _dequantize_input(val: ca.func.Value, qinfo: dict | None, ttype: int) -> ca.func.Value:
    if ttype in (tflite.TensorType.INT32, tflite.TensorType.INT64) and qinfo is None:
        return val
    if ttype == tflite.TensorType.FLOAT32:
        return ca.cast(val, ca.float16)
    if ttype == tflite.TensorType.FLOAT16:
        return val
    if qinfo is None:
        return ca.cast(val, ca.float16)
    scales = np.array(float(qinfo["scales"][0]), dtype=np.float16)
    zp_val = np.array(float(qinfo["zps"][0]), dtype=np.float16)
    return ca.broadcasting_mul(ca.broadcasting_sub(ca.cast(val, ca.float16), zp_val), scales)


def _quantize_output(val: ca.func.Value, qinfo: dict | None, ttype: int) -> ca.func.Value:
    if ttype == tflite.TensorType.FLOAT32:
        return ca.cast(val, ca.float32)
    if ttype == tflite.TensorType.FLOAT16:
        return val
    if ttype == tflite.TensorType.INT32:
        return ca.cast(val, ca.int32)
    if qinfo is None:
        return ca.cast(val, _CA_DTYPE[ttype])
    ax, dim = _pick_quant_axis(val, prefer_last=True)
    scales = np.full((dim,), float(qinfo["scales"][0]), dtype=np.float16)
    zp_val = int(qinfo["zps"][0])
    if ttype == tflite.TensorType.UINT8:
        zp_stor = np.full((dim,), zp_val, dtype=np.uint8)
    else:
        zp_stor = np.full((dim,), zp_val, dtype=np.int8)
    zp_f16 = np.zeros((dim,), dtype=np.float16)
    return ca.quantize(val, scales, zp_stor, zp_f16, ax)


def _dequantize_weights_oihw(
    arr: np.ndarray, qinfo: dict, axis: int = 0
) -> ca.func.Value:
    if qinfo["ttype"] == tflite.TensorType.UINT8 or len(qinfo["scales"]) == 1:
        w_f = (arr.astype(np.float32) - qinfo["zps"]) * qinfo["scales"]
        reduce_axes = tuple(i for i in range(arr.ndim) if i != axis)
        max_abs = np.maximum(np.max(np.abs(w_f), axis=reduce_axes), 1e-12)
        sym_s = np.maximum((max_abs / 127.0).astype(np.float16), np.float16(1e-6))
        bcast_shape = [arr.shape[axis] if i == axis else 1 for i in range(arr.ndim)]
        w_stor = np.clip(
            np.round(w_f / sym_s.astype(np.float32).reshape(bcast_shape)), -128, 127
        ).astype(np.int8)
        zp_stor = np.zeros((arr.shape[axis],), dtype=np.int8)
        zp_f16 = np.zeros((arr.shape[axis],), dtype=np.float16)
        return ca.dequantize(w_stor, sym_s, zp_stor, zp_f16, axis)
    scales = qinfo["scales"].astype(np.float16)
    w_stor = arr.astype(np.int8)
    zp_stor = qinfo["zps"].astype(np.int8)
    zp_f16 = np.zeros_like(scales, dtype=np.float16)
    return ca.dequantize(w_stor, scales, zp_stor, zp_f16, axis)


def _get_const_fp16(model: tflite.Model, sg: tflite.SubGraph, tid: int, nchw: bool = True) -> ca.func.Value:
    t = sg.Tensors(tid)
    arr = _get_buffer_array(model, t)
    q = _get_tensor_quant(t)
    if arr is None:
        raise ValueError(f"Expected constant tensor at {tid}")
    if q is not None:
        zp = q["zps"]
        f_arr = (arr.astype(np.float32) - zp) * q["scales"]
    else:
        f_arr = arr.astype(np.float32)
    if nchw and f_arr.ndim == 4:
        f_arr = np.ascontiguousarray(np.transpose(f_arr, (0, 3, 1, 2)))
    return ca.constant.constant(f_arr.astype(np.float16))


def _dequantize_const_f32(
    model: tflite.Model, sg: tflite.SubGraph, tid: int
) -> np.ndarray | None:
    if tid < 0:
        return None
    t = sg.Tensors(tid)
    arr = _get_buffer_array(model, t)
    if arr is None:
        return None
    q = _get_tensor_quant(t)
    if q is not None:
        return ((arr.astype(np.float32) - q["zps"]) * q["scales"]).astype(np.float32)
    return arr.astype(np.float32)


def _write_cpu_embeddings_bin(path: Path, emb_info: dict) -> None:
    word_emb = np.ascontiguousarray(emb_info["word_emb_fp16"], dtype="<f2")
    seg_pos_cf = np.ascontiguousarray(emb_info["seg_pos_cf_fp16"], dtype="<f2")
    order = emb_info["trigram_order"]
    header = struct.pack(
        "<8s6I3bBf24x",
        b"CAEMB001",
        1,
        int(emb_info["vocab_size"]),
        int(emb_info["word_dim"]),
        int(emb_info["num_segments"]),
        int(emb_info["hidden_dim"]),
        int(emb_info["seq_len"]),
        int(order[0]),
        int(order[1]),
        int(order[2]),
        0,
        float(emb_info["mask_add_scale"]),
    )
    assert len(header) == 64
    path.write_bytes(header + word_emb.tobytes() + seg_pos_cf.tobytes())


def _detect_mobilebert_cpu_embeddings(
    model: tflite.Model,
    sg: tflite.SubGraph,
    opcodes: list[str],
    in_indices: list[int],
    shapes_nhwc: dict[int, list[int]],
    prod_op: dict[int, int],
    consumers: dict[int, list[int]],
    batch_size: int,
) -> dict | None:
    if batch_size != 1 or len(in_indices) != 3:
        return None
    in_shapes = [shapes_nhwc.get(tid, []) for tid in in_indices]
    if not all(
        sg.Tensors(tid).Type() == tflite.TensorType.INT32
        and len(s) == 2
        and s[0] == 1
        and s[1] > 1
        for tid, s in zip(in_indices, in_shapes)
    ):
        return None
    seq_len = in_shapes[0][1]
    if any(s[1] != seq_len for s in in_shapes):
        return None

    def _op_name(oi: int) -> str:
        return opcodes[sg.Operators(oi).OpcodeIndex()]

    def _single_consumer(tid: int) -> int | None:
        cs = consumers.get(tid, [])
        return cs[0] if len(cs) == 1 else None

    def _is_const_fc(oi: int) -> bool:
        op = sg.Operators(oi)
        if _op_name(oi) != "FULLY_CONNECTED" or op.InputsLength() < 2:
            return False
        return _get_buffer_array(model, sg.Tensors(op.Inputs(1))) is not None

    skip: set[int] = set()

    # Chain 1: input_ids -> [RESHAPE] -> GATHER(word_emb) -> [RESHAPE]
    #          -> CONCAT(cur + two STRIDED_SLICE/PAD shifts) -> [RESHAPE] -> const FC
    cur_id_tid = in_indices[0]
    oi = _single_consumer(cur_id_tid)
    if oi is None:
        return None
    if _op_name(oi) == "RESHAPE":
        skip.add(oi)
        cur_id_tid = sg.Operators(oi).Outputs(0)
        oi = _single_consumer(cur_id_tid)
        if oi is None:
            return None
    if _op_name(oi) != "GATHER":
        return None
    g_word = sg.Operators(oi)
    word_emb_tid = g_word.Inputs(0)
    word_arr = _dequantize_const_f32(model, sg, word_emb_tid)
    if word_arr is None or word_arr.ndim != 2:
        return None
    vocab_size, word_dim = int(word_arr.shape[0]), int(word_arr.shape[1])
    skip.add(oi)
    cur_tid = g_word.Outputs(0)

    # Allow optional RESHAPE to [1, L, D].
    if shapes_nhwc.get(cur_tid) != [1, seq_len, word_dim]:
        r_oi = _single_consumer(cur_tid)
        if r_oi is None or _op_name(r_oi) != "RESHAPE":
            return None
        skip.add(r_oi)
        cur_tid = sg.Operators(r_oi).Outputs(0)
        if shapes_nhwc.get(cur_tid) != [1, seq_len, word_dim]:
            return None

    # Expect cur_tid to feed exactly one CONCATENATION and two STRIDED_SLICE ops.
    cur_cons = consumers.get(cur_tid, [])
    concat_ops = [c for c in cur_cons if _op_name(c) == "CONCATENATION"]
    if len(concat_ops) != 1 or len(cur_cons) != 3:
        return None
    concat_oi = concat_ops[0]
    concat_op = sg.Operators(concat_oi)
    if concat_op.InputsLength() != 3:
        return None

    trigram_order: list[int] = []
    for k in range(3):
        b_tid = concat_op.Inputs(k)
        if b_tid == cur_tid:
            trigram_order.append(0)
            continue
        p_oi = prod_op.get(b_tid)
        if p_oi is None or _op_name(p_oi) != "PAD":
            return None
        pad_op = sg.Operators(p_oi)
        paddings = _get_buffer_array(model, sg.Tensors(pad_op.Inputs(1)))
        if paddings is None or paddings.shape != (3, 2):
            return None
        p_list = paddings.astype(np.int32).tolist()
        if p_list == [[0, 0], [0, 1], [0, 0]]:
            shift = 1
        elif p_list == [[0, 0], [1, 0], [0, 0]]:
            shift = -1
        else:
            return None
        ss_tid = pad_op.Inputs(0)
        ss_oi = prod_op.get(ss_tid)
        if ss_oi is None or _op_name(ss_oi) != "STRIDED_SLICE":
            return None
        ss_op = sg.Operators(ss_oi)
        if ss_op.Inputs(0) != cur_tid:
            return None
        if _single_consumer(b_tid) != concat_oi or _single_consumer(ss_tid) != p_oi:
            return None
        skip.add(ss_oi)
        skip.add(p_oi)
        trigram_order.append(shift)

    if sorted(trigram_order) != [-1, 0, 1]:
        return None
    skip.add(concat_oi)
    trigram_tid = concat_op.Outputs(0)

    # Allow optional RESHAPE to [L, 3*D] or [1, L, 3*D] feeding a const FC.
    next_oi = _single_consumer(trigram_tid)
    if next_oi is None:
        return None
    if _op_name(next_oi) == "RESHAPE":
        r_out = sg.Operators(next_oi).Outputs(0)
        r_shape = shapes_nhwc.get(r_out, [])
        fc_oi = _single_consumer(r_out)
        if (
            fc_oi is None
            or not _is_const_fc(fc_oi)
            or r_shape not in ([seq_len, 3 * word_dim], [1, seq_len, 3 * word_dim])
        ):
            return None
        skip.add(next_oi)
        trigram_tid = r_out
    elif not _is_const_fc(next_oi):
        return None

    # Chain 2: input_mask -> CAST -> [QUANTIZE] -> RESHAPE -> MUL(ones) -> RESHAPE(mask_mul)
    #          -> SUB(1.0, mask_mul) -> MUL(..., scale)(mask_add)
    m_tid = in_indices[1]
    oi = _single_consumer(m_tid)
    if oi is None or _op_name(oi) != "CAST":
        return None
    skip.add(oi)
    m_tid = sg.Operators(oi).Outputs(0)

    oi = _single_consumer(m_tid)
    if oi is None:
        return None
    if _op_name(oi) == "QUANTIZE":
        skip.add(oi)
        m_tid = sg.Operators(oi).Outputs(0)
        oi = _single_consumer(m_tid)
        if oi is None:
            return None
    if _op_name(oi) != "RESHAPE":
        return None
    skip.add(oi)
    m_tid = sg.Operators(oi).Outputs(0)
    if shapes_nhwc.get(m_tid) != [1, 1, seq_len]:
        return None

    oi = _single_consumer(m_tid)
    if oi is None or _op_name(oi) != "MUL":
        return None
    mul_op = sg.Operators(oi)
    other_tid = mul_op.Inputs(1) if mul_op.Inputs(0) == m_tid else mul_op.Inputs(0)
    ones_arr = _dequantize_const_f32(model, sg, other_tid)
    if (
        ones_arr is None
        or list(ones_arr.shape) != [1, seq_len, 1]
        or not np.allclose(ones_arr, 1.0, atol=1e-2)
    ):
        return None
    skip.add(oi)
    m_tid = mul_op.Outputs(0)

    oi = _single_consumer(m_tid)
    if oi is None or _op_name(oi) != "RESHAPE":
        return None
    skip.add(oi)
    mask_mul_tid = sg.Operators(oi).Outputs(0)
    if shapes_nhwc.get(mask_mul_tid) != [1, 1, seq_len, seq_len]:
        return None

    sub_ops = [c for c in consumers.get(mask_mul_tid, []) if _op_name(c) == "SUB"]
    if len(sub_ops) != 1:
        return None
    sub_oi = sub_ops[0]
    sub_op = sg.Operators(sub_oi)
    one_arr = _dequantize_const_f32(model, sg, sub_op.Inputs(0))
    if (
        sub_op.Inputs(1) != mask_mul_tid
        or one_arr is None
        or one_arr.size != 1
        or not np.isclose(float(one_arr.reshape(())), 1.0, atol=1e-2)
    ):
        return None
    sub_out_tid = sub_op.Outputs(0)
    mul_add_oi = _single_consumer(sub_out_tid)
    if mul_add_oi is None or _op_name(mul_add_oi) != "MUL":
        return None
    mul_add_op = sg.Operators(mul_add_oi)
    scale_tid = (
        mul_add_op.Inputs(1) if mul_add_op.Inputs(0) == sub_out_tid else mul_add_op.Inputs(0)
    )
    scale_arr = _dequantize_const_f32(model, sg, scale_tid)
    if scale_arr is None or scale_arr.size != 1:
        return None
    mask_add_scale = float(scale_arr.reshape(()))
    mask_add_tid = mul_add_op.Outputs(0)
    if shapes_nhwc.get(mask_add_tid) != [1, 1, seq_len, seq_len]:
        return None
    skip.add(sub_oi)
    skip.add(mul_add_oi)

    # Verify remaining consumers of mask_mul_tid and mask_add_tid are elementwise MUL/ADD.
    if not all(
        c in skip or _op_name(c) == "MUL" for c in consumers.get(mask_mul_tid, [])
    ):
        return None
    if not all(
        c in skip or _op_name(c) == "ADD" for c in consumers.get(mask_add_tid, [])
    ):
        return None

    # Chain 3: segment_ids -> GATHER(seg_emb) -> ADD(proj, seg) -> ADD(..., pos_emb)
    seg_g_oi = _single_consumer(in_indices[2])
    if seg_g_oi is None or _op_name(seg_g_oi) != "GATHER":
        return None
    g_seg = sg.Operators(seg_g_oi)
    seg_emb_tid = g_seg.Inputs(0)
    seg_arr = _dequantize_const_f32(model, sg, seg_emb_tid)
    if seg_arr is None or seg_arr.ndim != 2:
        return None
    num_segments, hidden_dim = int(seg_arr.shape[0]), int(seg_arr.shape[1])
    seg_tid = g_seg.Outputs(0)
    if shapes_nhwc.get(seg_tid) != [1, seq_len, hidden_dim]:
        return None
    skip.add(seg_g_oi)

    add1_oi = _single_consumer(seg_tid)
    if add1_oi is None or _op_name(add1_oi) != "ADD":
        return None
    add1_out_tid = sg.Operators(add1_oi).Outputs(0)
    add2_oi = _single_consumer(add1_out_tid)
    if add2_oi is None or _op_name(add2_oi) != "ADD":
        return None
    add2_op = sg.Operators(add2_oi)
    pos_tid = (
        add2_op.Inputs(1) if add2_op.Inputs(0) == add1_out_tid else add2_op.Inputs(0)
    )
    pos_arr = _dequantize_const_f32(model, sg, pos_tid)
    if pos_arr is None or pos_arr.size != seq_len * hidden_dim:
        return None
    pos_f32 = pos_arr.reshape(seq_len, hidden_dim)
    add2_out_tid = add2_op.Outputs(0)
    skip.add(add2_oi)

    seg_pos_cf_fp16 = (seg_arr[:, :, None] + pos_f32.T[None, :, :]).astype(np.float16)

    return {
        "vocab_size": vocab_size,
        "word_dim": word_dim,
        "num_segments": num_segments,
        "hidden_dim": hidden_dim,
        "seq_len": seq_len,
        "trigram_order": trigram_order,
        "mask_add_scale": mask_add_scale,
        "word_emb_fp16": word_arr.astype(np.float16),
        "seg_pos_cf_fp16": seg_pos_cf_fp16,
        "trigram_tid": trigram_tid,
        "seg_tid": seg_tid,
        "mask_mul_tid": mask_mul_tid,
        "mask_add_tid": mask_add_tid,
        "add1_op": add1_oi,
        "add2_op": add2_oi,
        "add1_out_tid": add1_out_tid,
        "add2_out_tid": add2_out_tid,
        "skip_ops": skip,
    }


def convert_tflite_to_coreai(
    tflite_path: Path,
    output_aimodel: Path,
    symmetric_w8a8: bool = True,
    batch_size: int = 1,
    in_graph_nms: bool = False,
    nhwc_output: bool = False,
    cpu_embeddings: bool = True,
) -> None:
    model = tflite.Model.GetRootAsModel(tflite_path.read_bytes(), 0)
    sg = model.Subgraphs(0)
    opcodes = []
    custom_codes = []
    for i in range(model.OperatorCodesLength()):
        oc = model.OperatorCodes(i)
        code = oc.BuiltinCode()
        opcodes.append(_BUILTIN_OP_NAMES.get(code, f"OP_{code}"))
        custom_codes.append(
            oc.CustomCode().decode("utf-8") if oc.CustomCode() is not None else ""
        )

    in_indices = [sg.Inputs(i) for i in range(sg.InputsLength())]
    in_names = []
    in_shapes_raw = []
    in_mlir_specs = []
    has_4d_input = False
    for tid in in_indices:
        in_tensor = sg.Tensors(tid)
        in_shape = [in_tensor.Shape(i) for i in range(in_tensor.ShapeLength())]
        if batch_size > 1 and len(in_shape) >= 2 and in_shape[0] == 1:
            in_shape[0] = batch_size
        in_shapes_raw.append(in_shape)
        if len(in_shape) == 4:
            has_4d_input = True
            in_mlir_shape = _nhwc_to_nchw_shape(in_shape)
        else:
            in_mlir_shape = tuple(in_shape)
        in_mlir_specs.append((in_mlir_shape, _CA_DTYPE[in_tensor.Type()]))
        if len(in_indices) == 1:
            in_names.append("images")
        else:
            in_names.append(in_tensor.Name().decode("utf-8"))
    out_indices = [sg.Outputs(i) for i in range(sg.OutputsLength())]
    shapes_nhwc: dict[int, list[int]] = {}
    for ti in range(sg.TensorsLength()):
        t = sg.Tensors(ti)
        s = [t.Shape(j) for j in range(t.ShapeLength())]
        if batch_size > 1 and _get_buffer_array(model, t) is None and len(s) >= 2 and s[0] == 1:
            s[0] = batch_size
        shapes_nhwc[ti] = s

    # Build producer/consumer maps for pattern fusion pre-passes.
    prod_op: dict[int, int] = {}
    consumers: dict[int, list[int]] = {}
    for _oi in range(sg.OperatorsLength()):
        _op = sg.Operators(_oi)
        for _k in range(_op.OutputsLength()):
            _oid = _op.Outputs(_k)
            if _oid >= 0:
                prod_op[_oid] = _oi
        for _k in range(_op.InputsLength()):
            _iid = _op.Inputs(_k)
            if _iid >= 0:
                consumers.setdefault(_iid, []).append(_oi)

    # Pre-pass 1: fuse 4-head unrolled attention matmuls (CONCATENATION of 4 dynamic FC heads)
    # into a single 4D batch_matmul.
    fused_concats: dict[int, tuple[int, int]] = {}
    skip_ops: set[int] = set()

    def _trace_unrolled_lhs(fc_in_tid: int) -> tuple[int, list[int]] | None:
        # RESHAPE(4D->3D) -> SLICE -> RESHAPE(3D->2D) -> FC.in[0]
        if fc_in_tid not in prod_op:
            return None
        r2_i = prod_op[fc_in_tid]
        r2 = sg.Operators(r2_i)
        if opcodes[r2.OpcodeIndex()] != "RESHAPE":
            return None
        sl_tid = r2.Inputs(0)
        if sl_tid not in prod_op:
            return None
        sl_i = prod_op[sl_tid]
        sl = sg.Operators(sl_i)
        if opcodes[sl.OpcodeIndex()] != "SLICE":
            return None
        r3_tid = sl.Inputs(0)
        if r3_tid not in prod_op:
            return None
        r3_i = prod_op[r3_tid]
        r3 = sg.Operators(r3_i)
        if opcodes[r3.OpcodeIndex()] != "RESHAPE":
            return None
        src_4d = r3.Inputs(0)
        if len(shapes_nhwc.get(src_4d, [])) != 4:
            return None
        return src_4d, [r2_i, sl_i, r3_i]

    def _trace_unrolled_rhs(fc_in_tid: int) -> tuple[int, list[int]] | None:
        # RESHAPE(4D->3D) -> SLICE -> RESHAPE(3D->2D) -> TRANSPOSE -> FC.in[1]
        if fc_in_tid not in prod_op:
            return None
        tr_i = prod_op[fc_in_tid]
        tr = sg.Operators(tr_i)
        if opcodes[tr.OpcodeIndex()] != "TRANSPOSE":
            return None
        lhs = _trace_unrolled_lhs(tr.Inputs(0))
        if lhs is None:
            return None
        src_4d, ops = lhs
        return src_4d, [tr_i] + ops

    for _oi in range(sg.OperatorsLength()):
        _op = sg.Operators(_oi)
        if opcodes[_op.OpcodeIndex()] == "CONCATENATION" and _op.InputsLength() == 4:
            _ins = [_op.Inputs(_k) for _k in range(4)]
            if not all(
                _tid in prod_op
                and opcodes[sg.Operators(prod_op[_tid]).OpcodeIndex()] == "FULLY_CONNECTED"
                and _get_buffer_array(model, sg.Tensors(sg.Operators(prod_op[_tid]).Inputs(1))) is None
                for _tid in _ins
            ):
                continue
            lhs_heads = []
            rhs_heads = []
            all_skip = []
            valid = True
            for _tid in _ins:
                _fc_i = prod_op[_tid]
                _fc = sg.Operators(_fc_i)
                ltr = _trace_unrolled_lhs(_fc.Inputs(0))
                rtr = _trace_unrolled_rhs(_fc.Inputs(1))
                if ltr is None or rtr is None:
                    valid = False
                    break
                lhs_heads.append(ltr[0])
                rhs_heads.append(rtr[0])
                all_skip.append(_fc_i)
                all_skip.extend(ltr[1])
                all_skip.extend(rtr[1])
            if valid and len(set(lhs_heads)) == 1 and len(set(rhs_heads)) == 1:
                fused_concats[_oi] = (lhs_heads[0], rhs_heads[0])
                skip_ops.update(all_skip)

    # Pre-pass 2: attention Q/K/V/Context transpose elimination around channel-first [1, C, 1, M].
    # Pattern A: RESHAPE([M,H*D]|[1,M,H*D]->[1,M,H,D]) -> TRANSPOSE([0,2,1,3]->[1,H,M,D])
    #            [-> TRANSPOSE([0,1,3,2]->[1,H,D,M])]
    # Pattern B: TRANSPOSE([0,2,1,3]: [1,H,M,D]->[1,M,H,D]) -> RESHAPE([M,H*D]|[1,M,H*D]) -> const FC
    pattern_a_k: dict[int, int] = {}  # T2 op index -> original cf_src tid
    pattern_a_qv: dict[int, int] = {}  # T1 op index -> original cf_src tid
    pattern_b_reshape: dict[int, int] = {}  # R op index -> original src_4d tid
    out_set = set(out_indices)

    def _is_const_fc_op(op_idx: int) -> bool:
        _op = sg.Operators(op_idx)
        return (
            opcodes[_op.OpcodeIndex()] == "FULLY_CONNECTED"
            and _get_buffer_array(model, sg.Tensors(_op.Inputs(1))) is not None
        )

    def _get_perm(tr_op: tflite.Operator) -> list[int] | None:
        if tr_op.InputsLength() < 2:
            return None
        arr = _get_buffer_array(model, sg.Tensors(tr_op.Inputs(1)))
        if arr is None:
            return None
        return [int(x) for x in arr.astype(np.int32).flatten()]

    for _oi in range(sg.OperatorsLength()):
        if _oi in skip_ops:
            continue
        _op = sg.Operators(_oi)
        _name = opcodes[_op.OpcodeIndex()]

        # Pattern A
        if _name == "RESHAPE":
            src_tid = _op.Inputs(0)
            out_tid = _op.Outputs(0)
            s_in = shapes_nhwc.get(src_tid, [])
            s_out = shapes_nhwc.get(out_tid, [])
            if (
                len(s_in) in (2, 3)
                and len(s_out) == 4
                and s_out[0] == 1
                and s_in[-1] == s_out[2] * s_out[3]
                and (s_in[0] if len(s_in) == 2 else s_in[1]) == s_out[1]
                and out_tid not in out_set
            ):
                r_cons = consumers.get(out_tid, [])
                if len(r_cons) == 1 and r_cons[0] not in skip_ops:
                    t1_i = r_cons[0]
                    t1 = sg.Operators(t1_i)
                    if (
                        opcodes[t1.OpcodeIndex()] == "TRANSPOSE"
                        and _get_perm(t1) == [0, 2, 1, 3]
                    ):
                        t1_out = t1.Outputs(0)
                        t1_cons = consumers.get(t1_out, [])
                        if (
                            t1_out not in out_set
                            and len(t1_cons) == 1
                            and t1_cons[0] not in skip_ops
                            and opcodes[sg.Operators(t1_cons[0]).OpcodeIndex()] == "TRANSPOSE"
                            and _get_perm(sg.Operators(t1_cons[0])) == [0, 1, 3, 2]
                        ):
                            t2_i = t1_cons[0]
                            pattern_a_k[t2_i] = src_tid
                            skip_ops.add(_oi)
                            skip_ops.add(t1_i)
                        else:
                            pattern_a_qv[t1_i] = src_tid
                            skip_ops.add(_oi)

        # Pattern B
        elif _name == "TRANSPOSE" and _get_perm(_op) == [0, 2, 1, 3]:
            src_tid = _op.Inputs(0)
            out_tid = _op.Outputs(0)
            s_in = shapes_nhwc.get(src_tid, [])
            s_out = shapes_nhwc.get(out_tid, [])
            if len(s_in) == 4 and s_in[0] == 1 and len(s_out) == 4 and out_tid not in out_set:
                t_cons = consumers.get(out_tid, [])
                if len(t_cons) == 1 and t_cons[0] not in skip_ops:
                    r_i = t_cons[0]
                    r_op = sg.Operators(r_i)
                    if opcodes[r_op.OpcodeIndex()] == "RESHAPE":
                        r_out = r_op.Outputs(0)
                        r_s = shapes_nhwc.get(r_out, [])
                        r_cons = consumers.get(r_out, [])
                        if (
                            r_out not in out_set
                            and len(r_s) in (2, 3)
                            and r_s[-1] == s_out[2] * s_out[3]
                            and (r_s[0] if len(r_s) == 2 else r_s[1]) == s_out[1]
                            and len(r_cons) > 0
                            and all(_is_const_fc_op(c) for c in r_cons)
                        ):
                            pattern_b_reshape[r_i] = src_tid
                            skip_ops.add(_oi)

    cpu_emb_info = None
    if cpu_embeddings:
        cpu_emb_info = _detect_mobilebert_cpu_embeddings(
            model,
            sg,
            opcodes,
            in_indices,
            shapes_nhwc,
            prod_op,
            consumers,
            batch_size,
        )
        if cpu_emb_info is not None:
            skip_ops.update(cpu_emb_info["skip_ops"])
            l_seq = cpu_emb_info["seq_len"]
            d_word = cpu_emb_info["word_dim"]
            h_dim = cpu_emb_info["hidden_dim"]
            in_names = [
                "trigram_emb",
                "seg_pos_emb",
                "attn_mask_mul",
                "attn_mask_add",
            ]
            in_mlir_specs = [
                ((1, 3 * d_word, 1, l_seq), ca.float16),
                ((1, h_dim, 1, l_seq), ca.float16),
                ((1, 1, 1, l_seq), ca.float16),
                ((1, 1, 1, l_seq), ca.float16),
            ]

    with ca.Context():
        mod = ca.Module.create()
        with mod:
            in_types = [ca.TensorType(s, dt)._to_mlir() for s, dt in in_mlir_specs]
            graph_op = coreai_dialect.GraphOp(
                name="main",
                input_types=in_types,
                result_types=[],
                input_names=in_names,
                loc=Location.unknown(),
            )
            with graph_op.block:
                env: dict[int, ca.func.Value] = {}
                is_nchw: dict[int, bool] = {}
                is_cf: dict[int, bool] = {}
                skip_output_quant: set[int] = set()

                if cpu_emb_info is not None:
                    env[cpu_emb_info["trigram_tid"]] = graph_op.arguments[0]
                    is_nchw[cpu_emb_info["trigram_tid"]] = False
                    is_cf[cpu_emb_info["trigram_tid"]] = True
                    env[cpu_emb_info["seg_tid"]] = graph_op.arguments[1]
                    is_nchw[cpu_emb_info["seg_tid"]] = False
                    is_cf[cpu_emb_info["seg_tid"]] = True
                    env[cpu_emb_info["mask_mul_tid"]] = graph_op.arguments[2]
                    is_nchw[cpu_emb_info["mask_mul_tid"]] = False
                    is_cf[cpu_emb_info["mask_mul_tid"]] = False
                    env[cpu_emb_info["mask_add_tid"]] = graph_op.arguments[3]
                    is_nchw[cpu_emb_info["mask_add_tid"]] = False
                    is_cf[cpu_emb_info["mask_add_tid"]] = False
                else:
                    for arg_idx, tid in enumerate(in_indices):
                        t = sg.Tensors(tid)
                        in_q = _get_tensor_quant(t)
                        env[tid] = _dequantize_input(
                            graph_op.arguments[arg_idx], in_q, t.Type()
                        )
                        is_nchw[tid] = len(in_shapes_raw[arg_idx]) == 4
                        is_cf[tid] = False

                def get_val(tid: int) -> ca.func.Value:
                    if tid in env:
                        return env[tid]
                    v = _get_const_fp16(model, sg, tid, nchw=has_4d_input)
                    env[tid] = v
                    is_nchw[tid] = has_4d_input and len(shapes_nhwc[tid]) == 4
                    is_cf[tid] = False
                    return v

                def to_std(tid: int) -> ca.func.Value:
                    v = get_val(tid)
                    if not is_cf.get(tid, False):
                        return v
                    s = shapes_nhwc[tid]
                    c = s[-1]
                    m = int(np.prod(s)) // c
                    if m == 1:
                        return ca.reshape(v, s)
                    return ca.reshape(
                        ca.transpose(
                            ca.reshape(v, [c, m]),
                            np.array([1, 0], dtype=np.uint32),
                        ),
                        s,
                    )

                def to_cf(tid: int) -> ca.func.Value:
                    v = get_val(tid)
                    if is_cf.get(tid, False):
                        return v
                    s = shapes_nhwc[tid]
                    if is_nchw.get(tid, False) and len(s) == 4 and s[0] == 1 and s[1] == 1 and s[2] == 1:
                        return v
                    c = s[-1]
                    m = int(np.prod(s)) // c
                    if m == 1:
                        return ca.reshape(v, [1, c, 1, 1])
                    return ca.reshape(
                        ca.transpose(
                            ca.reshape(v, [m, c]),
                            np.array([1, 0], dtype=np.uint32),
                        ),
                        [1, c, 1, m],
                    )

                def emit_qdq(val_fp16: ca.func.Value, qinfo: dict | None) -> ca.func.Value:
                    return _emit_sym_qdq(val_fp16, qinfo, skip_square_4d=not has_4d_input)

                for oi in range(sg.OperatorsLength()):
                    if cpu_emb_info is not None and oi == cpu_emb_info["add2_op"]:
                        src_tid = cpu_emb_info["add1_out_tid"]
                        dst_tid = cpu_emb_info["add2_out_tid"]
                        env[dst_tid] = env[src_tid]
                        is_nchw[dst_tid] = is_nchw.get(src_tid, False)
                        is_cf[dst_tid] = is_cf.get(src_tid, False)
                        continue
                    if oi in skip_ops:
                        continue
                    op = sg.Operators(oi)
                    op_name = opcodes[op.OpcodeIndex()]
                    custom_name = custom_codes[op.OpcodeIndex()]
                    in_ids = [op.Inputs(k) for k in range(op.InputsLength())]
                    out_ids = [op.Outputs(k) for k in range(op.OutputsLength())]
                    out_t = sg.Tensors(out_ids[0])
                    out_q = _get_tensor_quant(out_t)
                    if cpu_emb_info is not None and oi == cpu_emb_info["add1_op"]:
                        out_q = _get_tensor_quant(
                            sg.Tensors(cpu_emb_info["add2_out_tid"])
                        )

                    if op_name == "QUANTIZE":
                        src = get_val(in_ids[0])
                        res = emit_qdq(src, out_q) if symmetric_w8a8 else src
                        env[out_ids[0]] = res
                        is_nchw[out_ids[0]] = is_nchw.get(in_ids[0], False)
                        is_cf[out_ids[0]] = is_cf.get(in_ids[0], False)

                    elif op_name in ("CONV_2D", "DEPTHWISE_CONV_2D"):
                        x = get_val(in_ids[0])
                        in_s = shapes_nhwc[in_ids[0]]
                        w_t = sg.Tensors(in_ids[1])
                        w_arr = _get_buffer_array(model, w_t)
                        w_q = _get_tensor_quant(w_t)
                        b_t = sg.Tensors(in_ids[2]) if len(in_ids) > 2 and in_ids[2] >= 0 else None
                        b_arr = _get_buffer_array(model, b_t) if b_t is not None else None
                        b_q = _get_tensor_quant(b_t) if b_t is not None else None

                        if op_name == "CONV_2D":
                            opts = tflite.Conv2DOptions()
                            opts.Init(op.BuiltinOptions().Bytes, op.BuiltinOptions().Pos)
                            s_h, s_w = opts.StrideH(), opts.StrideW()
                            d_h, d_w = opts.DilationHFactor(), opts.DilationWFactor()
                            pad_type = opts.Padding()
                            act_fn = opts.FusedActivationFunction()
                            w_oihw = np.ascontiguousarray(np.transpose(w_arr, (0, 3, 1, 2)))
                            groups = 1
                        else:
                            opts = tflite.DepthwiseConv2DOptions()
                            opts.Init(op.BuiltinOptions().Bytes, op.BuiltinOptions().Pos)
                            s_h, s_w = opts.StrideH(), opts.StrideW()
                            d_h, d_w = opts.DilationHFactor(), opts.DilationWFactor()
                            pad_type = opts.Padding()
                            act_fn = opts.FusedActivationFunction()
                            w_oihw = np.ascontiguousarray(np.transpose(w_arr, (3, 0, 1, 2)))
                            groups = in_s[3]

                        k_h, k_w = w_oihw.shape[2], w_oihw.shape[3]
                        out_c = w_oihw.shape[0]
                        if pad_type == tflite.Padding.SAME:
                            pt, pb, pl, pr = _same_padding(
                                in_s[1], in_s[2], k_h, k_w, s_h, s_w, d_h, d_w
                            )
                            if pt or pb or pl or pr:
                                x = ca.pad(
                                    x,
                                    np.array([0, 0, 0, 0, pt, pb, pl, pr], dtype=np.uint32),
                                    np.array(0.0, dtype=np.float16),
                                )

                        w_dq = _dequantize_weights_oihw(w_oihw, w_q, axis=0)
                        y = ca.conv2d(x, w_dq, [s_h, s_w], [d_h, d_w], groups)
                        if b_arr is not None and b_q is not None:
                            b_fp16 = (b_arr.astype(np.float32) * b_q["scales"]).astype(np.float16)
                            y = ca.broadcasting_add(y, b_fp16.reshape(1, out_c, 1, 1))
                        y = _apply_activation(y, act_fn)
                        y = emit_qdq(y, out_q) if symmetric_w8a8 else _clamp_to_quant_range(y, out_q)
                        env[out_ids[0]] = y
                        is_nchw[out_ids[0]] = True
                        is_cf[out_ids[0]] = False

                    elif op_name == "AVERAGE_POOL_2D":
                        opts = tflite.Pool2DOptions()
                        opts.Init(op.BuiltinOptions().Bytes, op.BuiltinOptions().Pos)
                        k_h, k_w = opts.FilterHeight(), opts.FilterWidth()
                        s_h, s_w = opts.StrideH(), opts.StrideW()
                        in_s = shapes_nhwc[in_ids[0]]
                        c = in_s[3]
                        x = get_val(in_ids[0])
                        if opts.Padding() == tflite.Padding.SAME:
                            pt, pb, pl, pr = _same_padding(in_s[1], in_s[2], k_h, k_w, s_h, s_w, 1, 1)
                            if pt or pb or pl or pr:
                                x = ca.pad(
                                    x,
                                    np.array([0, 0, 0, 0, pt, pb, pl, pr], dtype=np.uint32),
                                    np.array(0.0, dtype=np.float16),
                                )
                        w_avg = np.full((c, 1, k_h, k_w), 1.0 / (k_h * k_w), dtype=np.float16)
                        y = ca.conv2d(x, w_avg, [s_h, s_w], [1, 1], c)
                        y = _apply_activation(y, opts.FusedActivationFunction())
                        if symmetric_w8a8:
                            y = emit_qdq(y, out_q)
                        env[out_ids[0]] = y
                        is_nchw[out_ids[0]] = True
                        is_cf[out_ids[0]] = False

                    elif op_name == "ADD":
                        opts = tflite.AddOptions()
                        opts.Init(op.BuiltinOptions().Bytes, op.BuiltinOptions().Pos)
                        cf0 = is_cf.get(in_ids[0], False)
                        cf1 = is_cf.get(in_ids[1], False)
                        s0 = shapes_nhwc[in_ids[0]]
                        s1 = shapes_nhwc[in_ids[1]]
                        if cf0 or cf1:
                            if cf0 and cf1:
                                y = ca.broadcasting_add(get_val(in_ids[0]), get_val(in_ids[1]))
                                out_cf = True
                            elif cf0 and len(s1) == 1 and s1[0] == s0[-1]:
                                y = ca.broadcasting_add(
                                    get_val(in_ids[0]), ca.reshape(get_val(in_ids[1]), [1, s1[0], 1, 1])
                                )
                                out_cf = True
                            elif cf1 and len(s0) == 1 and s0[0] == s1[-1]:
                                y = ca.broadcasting_add(
                                    ca.reshape(get_val(in_ids[0]), [1, s0[0], 1, 1]), get_val(in_ids[1])
                                )
                                out_cf = True
                            elif s0 == s1 and len(s0) in (2, 3):
                                y = ca.broadcasting_add(to_cf(in_ids[0]), to_cf(in_ids[1]))
                                out_cf = True
                            else:
                                y = ca.broadcasting_add(to_std(in_ids[0]), to_std(in_ids[1]))
                                out_cf = False
                            y = _apply_activation(y, opts.FusedActivationFunction())
                            y = emit_qdq(y, out_q) if symmetric_w8a8 else _clamp_to_quant_range(y, out_q)
                            env[out_ids[0]] = y
                            is_cf[out_ids[0]] = out_cf
                            is_nchw[out_ids[0]] = False
                        else:
                            y = ca.broadcasting_add(get_val(in_ids[0]), get_val(in_ids[1]))
                            y = _apply_activation(y, opts.FusedActivationFunction())
                            y = emit_qdq(y, out_q) if symmetric_w8a8 else _clamp_to_quant_range(y, out_q)
                            env[out_ids[0]] = y
                            is_nchw[out_ids[0]] = is_nchw.get(in_ids[0], False) or is_nchw.get(in_ids[1], False)
                            is_cf[out_ids[0]] = False

                    elif op_name == "RELU":
                        y = ca.relu(to_std(in_ids[0]))
                        if symmetric_w8a8:
                            y = emit_qdq(y, out_q)
                        env[out_ids[0]] = y
                        is_nchw[out_ids[0]] = is_nchw.get(in_ids[0], False)
                        is_cf[out_ids[0]] = False

                    elif op_name == "MINIMUM":
                        y = ca.broadcasting_minimum(to_std(in_ids[0]), to_std(in_ids[1]))
                        if symmetric_w8a8:
                            y = emit_qdq(y, out_q)
                        env[out_ids[0]] = y
                        is_nchw[out_ids[0]] = is_nchw.get(in_ids[0], False) or is_nchw.get(in_ids[1], False)
                        is_cf[out_ids[0]] = False

                    elif op_name == "MEAN":
                        opts = tflite.ReducerOptions()
                        opts.Init(op.BuiltinOptions().Bytes, op.BuiltinOptions().Pos)
                        axes_arr = _get_buffer_array(model, sg.Tensors(in_ids[1]))
                        in_rank = len(shapes_nhwc[in_ids[0]])
                        nchw_axes = [
                            _NHWC_TO_NCHW_AXIS[_normalize_axis(int(a), in_rank)]
                            for a in np.atleast_1d(axes_arr)
                        ]
                        y = ca.reduce_mean(get_val(in_ids[0]), nchw_axes)
                        if not opts.KeepDims():
                            y = ca.reshape(y, list(_nhwc_to_nchw_shape(shapes_nhwc[out_ids[0]])))
                        if symmetric_w8a8:
                            y = emit_qdq(y, out_q)
                        env[out_ids[0]] = y
                        is_nchw[out_ids[0]] = bool(
                            opts.KeepDims() and len(shapes_nhwc[out_ids[0]]) == 4
                        )
                        is_cf[out_ids[0]] = False

                    elif op_name == "FULLY_CONNECTED":
                        opts = tflite.FullyConnectedOptions()
                        opts.Init(op.BuiltinOptions().Bytes, op.BuiltinOptions().Pos)
                        w_t = sg.Tensors(in_ids[1])
                        w_arr = _get_buffer_array(model, w_t)
                        w_q = _get_tensor_quant(w_t)
                        b_t = sg.Tensors(in_ids[2]) if len(in_ids) > 2 and in_ids[2] >= 0 else None
                        b_arr = _get_buffer_array(model, b_t) if b_t is not None else None
                        b_q = _get_tensor_quant(b_t) if b_t is not None else None

                        if w_arr is not None:
                            out_dim, in_dim = w_arr.shape[0], w_arr.shape[1]
                            in_s = shapes_nhwc[in_ids[0]]
                            w_dq = _dequantize_weights_oihw(
                                np.ascontiguousarray(w_arr.reshape(out_dim, in_dim, 1, 1)),
                                w_q,
                                axis=0,
                            )
                            if (
                                is_nchw.get(in_ids[0], False)
                                and len(in_s) == 4
                                and in_s[1] == 1
                                and in_s[2] == 1
                                and in_s[0] > 1
                            ):
                                x_4d = get_val(in_ids[0])
                                y = ca.conv2d(x_4d, w_dq, [1, 1], [1, 1], 1)
                                if b_arr is not None and b_q is not None:
                                    b_fp16 = (b_arr.astype(np.float32) * b_q["scales"]).astype(np.float16)
                                    y = ca.broadcasting_add(y, b_fp16.reshape(1, out_dim, 1, 1))
                                y = _apply_activation(y, opts.FusedActivationFunction())
                                y = emit_qdq(y, out_q) if symmetric_w8a8 else _clamp_to_quant_range(y, out_q)
                                env[out_ids[0]] = ca.reshape(y, shapes_nhwc[out_ids[0]])
                                is_cf[out_ids[0]] = False
                                is_nchw[out_ids[0]] = False
                            else:
                                x_4d = to_cf(in_ids[0])
                                y = ca.conv2d(x_4d, w_dq, [1, 1], [1, 1], 1)
                                if b_arr is not None and b_q is not None:
                                    b_fp16 = (b_arr.astype(np.float32) * b_q["scales"]).astype(np.float16)
                                    y = ca.broadcasting_add(y, b_fp16.reshape(1, out_dim, 1, 1))
                                y = _apply_activation(y, opts.FusedActivationFunction())
                                y = emit_qdq(y, out_q) if symmetric_w8a8 else _clamp_to_quant_range(y, out_q)
                                env[out_ids[0]] = y
                                is_cf[out_ids[0]] = True
                                is_nchw[out_ids[0]] = False
                        else:
                            x = to_std(in_ids[0])
                            in_s = shapes_nhwc[in_ids[0]]
                            if len(in_s) == 4:
                                x = ca.reshape(x, [in_s[0], in_s[1] * in_s[2] * in_s[3]])
                            w_dq = ca.transpose(
                                to_std(in_ids[1]), np.array([1, 0], dtype=np.uint32)
                            )
                            out_dim = shapes_nhwc[in_ids[1]][0]
                            y = ca.batch_matmul(x, w_dq)
                            if b_arr is not None and b_q is not None:
                                b_fp16 = (b_arr.astype(np.float32) * b_q["scales"]).astype(np.float16)
                                y = ca.broadcasting_add(y, b_fp16.reshape(1, out_dim))
                            y = _apply_activation(y, opts.FusedActivationFunction())
                            y = emit_qdq(y, out_q) if symmetric_w8a8 else _clamp_to_quant_range(y, out_q)
                            env[out_ids[0]] = y
                            is_cf[out_ids[0]] = False
                            is_nchw[out_ids[0]] = False

                    elif op_name == "CONCATENATION" and oi in fused_concats:
                        l_id, r_id = fused_concats[oi]
                        y = ca.reshape(
                            ca.batch_matmul(to_std(l_id), to_std(r_id)),
                            shapes_nhwc[out_ids[0]],
                        )
                        if symmetric_w8a8:
                            y = emit_qdq(y, out_q)
                        env[out_ids[0]] = y
                        is_cf[out_ids[0]] = False
                        is_nchw[out_ids[0]] = False

                    elif op_name == "CONCATENATION":
                        opts = tflite.ConcatenationOptions()
                        opts.Init(op.BuiltinOptions().Bytes, op.BuiltinOptions().Pos)
                        out_shape = shapes_nhwc[out_ids[0]]
                        axis = _normalize_axis(opts.Axis(), len(out_shape))
                        nchw_in = any(is_nchw.get(tid, False) for tid in in_ids)
                        if nchw_in and len(out_shape) == 4:
                            axis = _NHWC_TO_NCHW_AXIS[axis]
                        y = ca.concat(axis, [to_std(tid) for tid in in_ids])
                        y = _apply_activation(y, opts.FusedActivationFunction())
                        if symmetric_w8a8:
                            y = emit_qdq(y, out_q)
                        env[out_ids[0]] = y
                        is_nchw[out_ids[0]] = nchw_in
                        is_cf[out_ids[0]] = False

                    elif op_name == "SPLIT":
                        opts = tflite.SplitOptions()
                        opts.Init(op.BuiltinOptions().Bytes, op.BuiltinOptions().Pos)
                        axis_arr = _get_buffer_array(model, sg.Tensors(in_ids[0]))
                        x_s = shapes_nhwc[in_ids[1]]
                        axis = _normalize_axis(int(np.atleast_1d(axis_arr)[0]), len(x_s))
                        nchw_in = is_nchw.get(in_ids[1], False)
                        if nchw_in and len(x_s) == 4:
                            nchw_s = _nhwc_to_nchw_shape(x_s)
                            axis = _NHWC_TO_NCHW_AXIS[axis]
                            dim_len = nchw_s[axis]
                        else:
                            dim_len = x_s[axis]
                        num_splits = opts.NumSplits()
                        sizes = np.full((num_splits,), dim_len // num_splits, dtype=np.uint32)
                        parts = ca.split(get_val(in_ids[1]), sizes, axis)
                        for idx, out_id in enumerate(out_ids):
                            env[out_id] = parts[idx]
                            is_nchw[out_id] = nchw_in
                            is_cf[out_id] = False

                    elif op_name == "RESIZE_BILINEAR":
                        opts = tflite.ResizeBilinearOptions()
                        opts.Init(op.BuiltinOptions().Bytes, op.BuiltinOptions().Pos)
                        in_s = shapes_nhwc[in_ids[0]]
                        out_s = shapes_nhwc[out_ids[0]]
                        out_nchw = list(_nhwc_to_nchw_shape(out_s))
                        if opts.AlignCorners() and out_s[1] > 1 and out_s[2] > 1:
                            sh = float(out_s[1] - 1) / float(in_s[1] - 1)
                            sw = float(out_s[2] - 1) / float(in_s[2] - 1)
                        else:
                            sh = float(out_s[1]) / float(in_s[1])
                            sw = float(out_s[2]) / float(in_s[2])
                        x_cur = get_val(in_ids[0])
                        if (
                            not opts.AlignCorners()
                            and sh == sw
                            and sh >= 4.0
                            and float(int(sh)) == sh
                            and (int(sh) & (int(sh) - 1)) == 0
                        ):
                            cur_h, cur_w = in_s[1], in_s[2]
                            n_b, c_b = out_nchw[0], out_nchw[1]
                            y = x_cur
                            while cur_h < out_s[1]:
                                cur_h *= 2
                                cur_w *= 2
                                y = ca.interpolate(
                                    y,
                                    [n_b, c_b, cur_h, cur_w],
                                    [1.0, 1.0, 2.0, 2.0],
                                    [0.0, 0.0, 0.0, 0.0],
                                    "linear",
                                )
                        else:
                            y = ca.interpolate(
                                x_cur,
                                out_nchw,
                                [1.0, 1.0, sh, sw],
                                [0.0, 0.0, 0.0, 0.0],
                                "linear",
                            )
                        if symmetric_w8a8:
                            y = emit_qdq(y, out_q)
                        env[out_ids[0]] = y
                        is_nchw[out_ids[0]] = True
                        is_cf[out_ids[0]] = False

                    elif op_name == "DEPTH_TO_SPACE":
                        opts = tflite.DepthToSpaceOptions()
                        opts.Init(op.BuiltinOptions().Bytes, op.BuiltinOptions().Pos)
                        bs = opts.BlockSize()
                        n, h, w, c_in = shapes_nhwc[in_ids[0]]
                        c_out = c_in // (bs * bs)
                        x = get_val(in_ids[0])
                        if out_ids[0] in out_set and nhwc_output:
                            # Legacy direct NCHW [n, bs, bs, c_out, h, w] -> NHWC [n, h*bs, w*bs, c_out].
                            x5 = ca.reshape(x, [n, bs, bs, c_out, h, w])
                            xt = ca.transpose(x5, np.array([0, 4, 1, 5, 2, 3], dtype=np.uint32))
                            y = ca.reshape(xt, [n, h * bs, w * bs, c_out])
                            if symmetric_w8a8:
                                y = emit_qdq(y, out_q)
                            env[out_ids[0]] = y
                            is_nchw[out_ids[0]] = False
                            is_cf[out_ids[0]] = False
                        else:
                            # Lower DEPTH_TO_SPACE via a fixed {0, 1} stride-bs conv_transpose2d in NCHW
                            # instead of a 6D transpose (61.8 ms -> 0.36 ms on M4 ANE, compact 5.93 MiB output).
                            w_ct = np.zeros((c_in, c_out, bs, bs), dtype=np.float16)
                            for dy in range(bs):
                                for dx in range(bs):
                                    for c_i in range(c_out):
                                        w_ct[(dy * bs + dx) * c_out + c_i, c_i, dy, dx] = 1.0
                            y = ca.conv_transpose2d(
                                x,
                                ca.constant.constant(w_ct),
                                np.array([bs, bs], dtype=np.uint32),
                                np.array([0, 0], dtype=np.uint32),
                                np.array([1, 1], dtype=np.uint32),
                                np.array([0, 0], dtype=np.uint32),
                                np.array(1, dtype=np.uint32),
                            )
                            if symmetric_w8a8:
                                y = emit_qdq(y, out_q)
                            env[out_ids[0]] = y
                            is_nchw[out_ids[0]] = out_ids[0] not in out_set
                            is_cf[out_ids[0]] = False

                    elif op_name == "ARG_MAX":
                        axis_arr = _get_buffer_array(model, sg.Tensors(in_ids[1]))
                        in_shape = shapes_nhwc[in_ids[0]]
                        axis = _normalize_axis(int(np.atleast_1d(axis_arr)[0]), len(in_shape))
                        x_arg = get_val(in_ids[0])
                        if (
                            len(in_shape) == 4
                            and axis == 3
                            and is_nchw.get(in_ids[0], False)
                            and out_ids[0] in out_set
                            and in_shape[3] <= 255
                        ):
                            # Pure-ANE NCHW exact first-index argmax quantized to uint8 avoids
                            # ANE->GPU partition splits and per-query intermediate IOSurface churn.
                            n, h, w, c = in_shape
                            m = ca.reshape(ca.reduce_max(x_arg, [1]), [n, 1, h, w])
                            eq = ca.cast(ca.broadcasting_equal(x_arg, m), ca.float16)
                            rev_idx = ca.constant.constant(
                                np.arange(c, 0, -1, dtype=np.float16).reshape(1, c, 1, 1)
                            )
                            best = ca.reshape(
                                ca.reduce_max(ca.broadcasting_mul(eq, rev_idx), [1]),
                                [n, 1, h, w],
                            )
                            idx = ca.broadcasting_sub(np.float16(c), best)
                            ax, dim = _pick_quant_axis(idx, prefer_last=True)
                            y = ca.quantize(
                                idx,
                                np.ones((dim,), dtype=np.float16),
                                np.zeros((dim,), dtype=np.uint8),
                                np.zeros((dim,), dtype=np.float16),
                                ax,
                            )
                            env[out_ids[0]] = y
                            is_nchw[out_ids[0]] = False
                            is_cf[out_ids[0]] = False
                            skip_output_quant.add(out_ids[0])
                        elif len(in_shape) == 4 and axis == 3:
                            x_arg = ca.transpose(x_arg, np.array([0, 2, 3, 1], dtype=np.uint32))
                            y = ca.argmax(x_arg, 3)
                            y = ca.reshape(y, shapes_nhwc[out_ids[0]])
                            env[out_ids[0]] = ca.cast(y, _CA_DTYPE[out_t.Type()])
                            is_nchw[out_ids[0]] = False
                            is_cf[out_ids[0]] = False
                        else:
                            if len(in_shape) == 4:
                                axis = _NHWC_TO_NCHW_AXIS[axis]
                            y = ca.argmax(x_arg, axis)
                            env[out_ids[0]] = ca.cast(y, _CA_DTYPE[out_t.Type()])
                            is_nchw[out_ids[0]] = False
                            is_cf[out_ids[0]] = False

                    elif op_name == "SOFTMAX":
                        y = ca.softmax(to_std(in_ids[0]), -1)
                        env[out_ids[0]] = y
                        is_nchw[out_ids[0]] = False
                        is_cf[out_ids[0]] = False

                    elif op_name == "LOGISTIC":
                        y = ca.sigmoid(to_std(in_ids[0]))
                        if symmetric_w8a8:
                            y = emit_qdq(y, out_q)
                        env[out_ids[0]] = y
                        is_nchw[out_ids[0]] = is_nchw.get(in_ids[0], False)
                        is_cf[out_ids[0]] = False

                    elif op_name == "RESHAPE":
                        if oi in pattern_b_reshape:
                            src_4d_id = pattern_b_reshape[oi]
                            s4 = shapes_nhwc[src_4d_id]  # [1, H, M, D]
                            h, m_seq, d = s4[1], s4[2], s4[3]
                            env[out_ids[0]] = ca.reshape(
                                ca.transpose(
                                    to_std(src_4d_id),
                                    np.array([0, 1, 3, 2], dtype=np.uint32),
                                ),
                                [1, h * d, 1, m_seq],
                            )
                            is_cf[out_ids[0]] = True
                            is_nchw[out_ids[0]] = False
                        else:
                            s_in = shapes_nhwc[in_ids[0]]
                            s_out = shapes_nhwc[out_ids[0]]
                            if (
                                is_cf.get(in_ids[0], False)
                                and len(s_in) in (2, 3)
                                and len(s_out) in (2, 3)
                                and s_in[-1] == s_out[-1]
                            ):
                                env[out_ids[0]] = get_val(in_ids[0])
                                is_cf[out_ids[0]] = True
                                is_nchw[out_ids[0]] = False
                            else:
                                x_r = to_std(in_ids[0])
                                if is_nchw.get(in_ids[0], False) and len(s_in) == 4:
                                    x_r = ca.transpose(x_r, np.array([0, 2, 3, 1], dtype=np.uint32))
                                env[out_ids[0]] = ca.reshape(x_r, s_out)
                                is_nchw[out_ids[0]] = False
                                is_cf[out_ids[0]] = False

                    elif op_name == "CAST":
                        x = to_std(in_ids[0])
                        target_dt = (
                            ca.int32
                            if out_t.Type() in (tflite.TensorType.INT32, tflite.TensorType.INT64)
                            else ca.float16
                        )
                        env[out_ids[0]] = ca.cast(x, target_dt)
                        is_nchw[out_ids[0]] = is_nchw.get(in_ids[0], False)
                        is_cf[out_ids[0]] = False

                    elif op_name == "DEQUANTIZE":
                        env[out_ids[0]] = to_std(in_ids[0])
                        is_nchw[out_ids[0]] = is_nchw.get(in_ids[0], False)
                        is_cf[out_ids[0]] = False

                    elif op_name == "GATHER":
                        opts = tflite.GatherOptions()
                        opts.Init(op.BuiltinOptions().Bytes, op.BuiltinOptions().Pos)
                        axis = opts.Axis()
                        if axis != 0:
                            raise NotImplementedError(f"GATHER axis={axis} not supported")
                        params = get_val(in_ids[0])
                        indices = ca.cast(to_std(in_ids[1]), ca.int32)
                        idx_shape = shapes_nhwc[in_ids[1]]
                        y = ca.gather_nd(params, ca.reshape(indices, list(idx_shape) + [1]))
                        env[out_ids[0]] = y
                        is_nchw[out_ids[0]] = False
                        is_cf[out_ids[0]] = False

                    elif op_name == "MUL":
                        opts = tflite.MulOptions()
                        opts.Init(op.BuiltinOptions().Bytes, op.BuiltinOptions().Pos)
                        cf0 = is_cf.get(in_ids[0], False)
                        cf1 = is_cf.get(in_ids[1], False)
                        s0 = shapes_nhwc[in_ids[0]]
                        s1 = shapes_nhwc[in_ids[1]]
                        if cf0 or cf1:
                            if cf0 and cf1:
                                y = ca.broadcasting_mul(get_val(in_ids[0]), get_val(in_ids[1]))
                                out_cf = True
                            elif cf0 and len(s1) == 1 and s1[0] == s0[-1]:
                                y = ca.broadcasting_mul(
                                    get_val(in_ids[0]), ca.reshape(get_val(in_ids[1]), [1, s1[0], 1, 1])
                                )
                                out_cf = True
                            elif cf1 and len(s0) == 1 and s0[0] == s1[-1]:
                                y = ca.broadcasting_mul(
                                    ca.reshape(get_val(in_ids[0]), [1, s0[0], 1, 1]), get_val(in_ids[1])
                                )
                                out_cf = True
                            elif s0 == s1 and len(s0) in (2, 3):
                                y = ca.broadcasting_mul(to_cf(in_ids[0]), to_cf(in_ids[1]))
                                out_cf = True
                            else:
                                y = ca.broadcasting_mul(to_std(in_ids[0]), to_std(in_ids[1]))
                                out_cf = False
                            y = _apply_activation(y, opts.FusedActivationFunction())
                            y = emit_qdq(y, out_q) if symmetric_w8a8 else _clamp_to_quant_range(y, out_q)
                            env[out_ids[0]] = y
                            is_cf[out_ids[0]] = out_cf
                            is_nchw[out_ids[0]] = False
                        else:
                            y = ca.broadcasting_mul(get_val(in_ids[0]), get_val(in_ids[1]))
                            y = _apply_activation(y, opts.FusedActivationFunction())
                            y = emit_qdq(y, out_q) if symmetric_w8a8 else _clamp_to_quant_range(y, out_q)
                            env[out_ids[0]] = y
                            is_nchw[out_ids[0]] = is_nchw.get(in_ids[0], False) or is_nchw.get(in_ids[1], False)
                            is_cf[out_ids[0]] = False

                    elif op_name == "SUB":
                        opts = tflite.SubOptions()
                        opts.Init(op.BuiltinOptions().Bytes, op.BuiltinOptions().Pos)
                        y = ca.broadcasting_sub(to_std(in_ids[0]), to_std(in_ids[1]))
                        y = _apply_activation(y, opts.FusedActivationFunction())
                        y = emit_qdq(y, out_q) if symmetric_w8a8 else _clamp_to_quant_range(y, out_q)
                        env[out_ids[0]] = y
                        is_nchw[out_ids[0]] = is_nchw.get(in_ids[0], False)
                        is_cf[out_ids[0]] = False

                    elif op_name == "MAXIMUM":
                        y = ca.broadcasting_maximum(to_std(in_ids[0]), to_std(in_ids[1]))
                        y = emit_qdq(y, out_q) if symmetric_w8a8 else _clamp_to_quant_range(y, out_q)
                        env[out_ids[0]] = y
                        is_nchw[out_ids[0]] = is_nchw.get(in_ids[0], False)
                        is_cf[out_ids[0]] = False

                    elif op_name == "PAD":
                        x = to_std(in_ids[0])
                        paddings = _get_buffer_array(model, sg.Tensors(in_ids[1])).astype(np.uint32).flatten()
                        y = ca.pad(x, paddings, np.array(0.0, dtype=np.float16))
                        env[out_ids[0]] = y
                        is_nchw[out_ids[0]] = False
                        is_cf[out_ids[0]] = False

                    elif op_name == "SLICE":
                        x = to_std(in_ids[0])
                        in_s = np.array(shapes_nhwc[in_ids[0]], dtype=np.int32)
                        begin = _get_buffer_array(model, sg.Tensors(in_ids[1])).astype(np.int32).flatten()
                        size = _get_buffer_array(model, sg.Tensors(in_ids[2])).astype(np.int32).flatten()
                        end = np.where(size < 0, in_s, begin + size).astype(np.int32)
                        strides = np.ones_like(begin, dtype=np.int32)
                        y = ca.slice_(x, begin, end, strides)
                        env[out_ids[0]] = y
                        is_nchw[out_ids[0]] = False
                        is_cf[out_ids[0]] = False

                    elif op_name == "STRIDED_SLICE":
                        opts = tflite.StridedSliceOptions()
                        opts.Init(op.BuiltinOptions().Bytes, op.BuiltinOptions().Pos)
                        bm = opts.BeginMask()
                        em = opts.EndMask()
                        in_s = shapes_nhwc[in_ids[0]]
                        begin = _get_buffer_array(model, sg.Tensors(in_ids[1])).astype(np.int32).flatten().copy()
                        end = _get_buffer_array(model, sg.Tensors(in_ids[2])).astype(np.int32).flatten().copy()
                        strides = _get_buffer_array(model, sg.Tensors(in_ids[3])).astype(np.int32).flatten().copy()
                        for d in range(len(in_s)):
                            if (bm >> d) & 1:
                                begin[d] = 0
                            elif begin[d] < 0:
                                begin[d] += in_s[d]
                            if (em >> d) & 1:
                                end[d] = in_s[d]
                            elif end[d] < 0:
                                end[d] += in_s[d]
                        y = ca.slice_(to_std(in_ids[0]), begin, end, strides)
                        env[out_ids[0]] = y
                        is_nchw[out_ids[0]] = False
                        is_cf[out_ids[0]] = False

                    elif op_name == "TRANSPOSE":
                        if oi in pattern_a_k:
                            src_tid = pattern_a_k[oi]
                            out_s = shapes_nhwc[out_ids[0]]  # [1, H, D, M]
                            env[out_ids[0]] = ca.reshape(to_cf(src_tid), out_s)
                            is_nchw[out_ids[0]] = False
                            is_cf[out_ids[0]] = False
                        elif oi in pattern_a_qv:
                            src_tid = pattern_a_qv[oi]
                            out_s = shapes_nhwc[out_ids[0]]  # [1, H, M, D]
                            h, m_seq, d = out_s[1], out_s[2], out_s[3]
                            env[out_ids[0]] = ca.transpose(
                                ca.reshape(to_cf(src_tid), [1, h, d, m_seq]),
                                np.array([0, 1, 3, 2], dtype=np.uint32),
                            )
                            is_nchw[out_ids[0]] = False
                            is_cf[out_ids[0]] = False
                        else:
                            x = to_std(in_ids[0])
                            if is_nchw.get(in_ids[0], False) and len(shapes_nhwc[in_ids[0]]) == 4:
                                x = ca.transpose(x, np.array([0, 2, 3, 1], dtype=np.uint32))
                            perm = _get_buffer_array(model, sg.Tensors(in_ids[1])).astype(np.uint32).flatten()
                            y = ca.transpose(x, perm)
                            env[out_ids[0]] = y
                            is_nchw[out_ids[0]] = False
                            is_cf[out_ids[0]] = False

                    elif op_name == "UNPACK":
                        opts = tflite.UnpackOptions()
                        opts.Init(op.BuiltinOptions().Bytes, op.BuiltinOptions().Pos)
                        num = opts.Num()
                        axis = opts.Axis()
                        parts = ca.split(to_std(in_ids[0]), np.ones((num,), dtype=np.uint32), axis)
                        for oid, part in zip(out_ids, parts):
                            env[oid] = ca.reshape(part, shapes_nhwc[oid])
                            is_nchw[oid] = False
                            is_cf[oid] = False

                    elif op_name == "CUSTOM" and custom_name == "TFLite_Detection_PostProcess":
                        c_opts = flexbuffers.Loads(op.CustomOptionsAsNumpy().tobytes())
                        y_scale = float(c_opts.get("y_scale", 10.0))
                        x_scale = float(c_opts.get("x_scale", 10.0))
                        h_scale = float(c_opts.get("h_scale", 5.0))
                        w_scale = float(c_opts.get("w_scale", 5.0))
                        score_thresh = float(c_opts.get("nms_score_threshold", 0.3))
                        iou_thresh = float(c_opts.get("nms_iou_threshold", 0.6))
                        max_det = int(c_opts.get("max_detections", 10))
                        num_anchors = shapes_nhwc[in_ids[0]][1]
                        num_fg = shapes_nhwc[in_ids[1]][2] - 1

                        boxes_raw = get_val(in_ids[0])  # [1, A, 4] fp16
                        scores_raw = get_val(in_ids[1])  # [1, A, C+1] fp16
                        anchors_t = sg.Tensors(in_ids[2])
                        anchors_arr = _get_buffer_array(model, anchors_t)
                        anchors_q = _get_tensor_quant(anchors_t)
                        if anchors_q is not None:
                            anchors_f = (
                                (anchors_arr.astype(np.float32) - anchors_q["zps"])
                                * anchors_q["scales"]
                            ).astype(np.float16)
                        else:
                            anchors_f = anchors_arr.astype(np.float16)
                        ay = ca.constant.constant(anchors_f[:, 0])
                        ax = ca.constant.constant(anchors_f[:, 1])
                        ah = ca.constant.constant(anchors_f[:, 2])
                        aw = ca.constant.constant(anchors_f[:, 3])

                        b2 = ca.reshape(boxes_raw, [num_anchors, 4])
                        ty, tx, th, tw = ca.split(
                            b2, np.array([1, 1, 1, 1], dtype=np.uint32), 1
                        )
                        ty = ca.reshape(ty, [num_anchors])
                        tx = ca.reshape(tx, [num_anchors])
                        th = ca.reshape(th, [num_anchors])
                        tw = ca.reshape(tw, [num_anchors])

                        yc = ca.broadcasting_add(
                            ca.broadcasting_mul(
                                ca.broadcasting_mul(ty, np.float16(1.0 / y_scale)), ah
                            ),
                            ay,
                        )
                        xc = ca.broadcasting_add(
                            ca.broadcasting_mul(
                                ca.broadcasting_mul(tx, np.float16(1.0 / x_scale)), aw
                            ),
                            ax,
                        )
                        h_box = ca.broadcasting_mul(
                            ca.exp(ca.broadcasting_mul(th, np.float16(1.0 / h_scale))), ah
                        )
                        w_box = ca.broadcasting_mul(
                            ca.exp(ca.broadcasting_mul(tw, np.float16(1.0 / w_scale))), aw
                        )
                        half = np.float16(0.5)
                        ymin_all = ca.broadcasting_sub(yc, ca.broadcasting_mul(h_box, half))
                        xmin_all = ca.broadcasting_sub(xc, ca.broadcasting_mul(w_box, half))
                        ymax_all = ca.broadcasting_add(yc, ca.broadcasting_mul(h_box, half))
                        xmax_all = ca.broadcasting_add(xc, ca.broadcasting_mul(w_box, half))
                        decoded_boxes = ca.concat(
                            1,
                            [
                                ca.reshape(ymin_all, [num_anchors, 1]),
                                ca.reshape(xmin_all, [num_anchors, 1]),
                                ca.reshape(ymax_all, [num_anchors, 1]),
                                ca.reshape(xmax_all, [num_anchors, 1]),
                            ],
                        )

                        scores_fg = ca.slice_(
                            scores_raw,
                            np.array([0, 0, 1], dtype=np.int32),
                            np.array([1, num_anchors, num_fg + 1], dtype=np.int32),
                            np.array([1, 1, 1], dtype=np.int32),
                        )
                        max_scores = ca.reshape(ca.reduce_max(scores_fg, [-1]), [num_anchors])
                        if not in_graph_nms:
                            env[out_ids[0]] = decoded_boxes
                            env[out_ids[1]] = ca.reshape(scores_fg, [num_anchors, num_fg])
                            env[out_ids[2]] = max_scores
                            out_indices = list(out_ids[:3])
                            for oid in out_indices:
                                is_nchw[oid] = False
                                is_cf[oid] = False
                            continue
                        best_classes = ca.reshape(ca.argmax(scores_fg, -1), [num_anchors])

                        k_top = min(32, num_anchors)
                        order = ca.argsort(max_scores, 0, True, False)
                        top_idx = ca.cast(
                            ca.slice_(
                                order,
                                np.array([0], dtype=np.int32),
                                np.array([k_top], dtype=np.int32),
                                np.array([1], dtype=np.int32),
                            ),
                            ca.int32,
                        )
                        top_scores = ca.gather_along_axis(max_scores, top_idx, 0)
                        top_classes = ca.cast(
                            ca.gather_along_axis(best_classes, top_idx, 0), ca.float16
                        )
                        top_boxes = ca.gather_nd(
                            decoded_boxes, ca.reshape(top_idx, [k_top, 1])
                        )

                        ymins = ca.reshape(
                            ca.slice_(
                                top_boxes,
                                np.array([0, 0], dtype=np.int32),
                                np.array([k_top, 1], dtype=np.int32),
                                np.array([1, 1], dtype=np.int32),
                            ),
                            [k_top],
                        )
                        xmins = ca.reshape(
                            ca.slice_(
                                top_boxes,
                                np.array([0, 1], dtype=np.int32),
                                np.array([k_top, 2], dtype=np.int32),
                                np.array([1, 1], dtype=np.int32),
                            ),
                            [k_top],
                        )
                        ymaxs = ca.reshape(
                            ca.slice_(
                                top_boxes,
                                np.array([0, 2], dtype=np.int32),
                                np.array([k_top, 3], dtype=np.int32),
                                np.array([1, 1], dtype=np.int32),
                            ),
                            [k_top],
                        )
                        xmaxs = ca.reshape(
                            ca.slice_(
                                top_boxes,
                                np.array([0, 3], dtype=np.int32),
                                np.array([k_top, 4], dtype=np.int32),
                                np.array([1, 1], dtype=np.int32),
                            ),
                            [k_top],
                        )
                        areas = ca.broadcasting_mul(
                            ca.relu(ca.broadcasting_sub(ymaxs, ymins)),
                            ca.relu(ca.broadcasting_sub(xmaxs, xmins)),
                        )
                        tril_mask = ca.constant.constant(
                            np.tril(np.ones((k_top, k_top), dtype=np.float16), k=-1)
                        )
                        y0_c = ca.reshape(ymins, [k_top, 1])
                        x0_c = ca.reshape(xmins, [k_top, 1])
                        y1_c = ca.reshape(ymaxs, [k_top, 1])
                        x1_c = ca.reshape(xmaxs, [k_top, 1])
                        a_c = ca.reshape(areas, [k_top, 1])

                        iy0 = ca.broadcasting_maximum(y0_c, ca.reshape(ymins, [1, k_top]))
                        ix0 = ca.broadcasting_maximum(x0_c, ca.reshape(xmins, [1, k_top]))
                        iy1 = ca.broadcasting_minimum(y1_c, ca.reshape(ymaxs, [1, k_top]))
                        ix1 = ca.broadcasting_minimum(x1_c, ca.reshape(xmaxs, [1, k_top]))
                        inter = ca.broadcasting_mul(
                            ca.relu(ca.broadcasting_sub(iy1, iy0)),
                            ca.relu(ca.broadcasting_sub(ix1, ix0)),
                        )
                        union = ca.broadcasting_add(
                            ca.broadcasting_sub(
                                ca.broadcasting_add(a_c, ca.reshape(areas, [1, k_top])),
                                inter,
                            ),
                            np.float16(1e-4),
                        )
                        iou_mat = ca.broadcasting_divide(inter, union)
                        same_cls = ca.cast(
                            ca.broadcasting_equal(
                                ca.reshape(top_classes, [k_top, 1]),
                                ca.reshape(top_classes, [1, k_top]),
                            ),
                            ca.float16,
                        )
                        iou_masked = ca.broadcasting_mul(
                            ca.broadcasting_mul(iou_mat, tril_mask), same_cls
                        )
                        max_iou = ca.reshape(ca.reduce_max(iou_masked, [1]), [k_top])
                        keep_mask = ca.broadcasting_and(
                            ca.broadcasting_greater(
                                np.float16(iou_thresh + 1e-3), max_iou
                            ),
                            ca.broadcasting_greater(
                                top_scores, np.float16(score_thresh - 1e-3)
                            ),
                        )
                        kept_scores = ca.broadcasting_where(
                            keep_mask, top_scores, np.float16(0.0)
                        )
                        sel_order = ca.argsort(kept_scores, 0, True, False)
                        sel_idx = ca.cast(
                            ca.slice_(
                                sel_order,
                                np.array([0], dtype=np.int32),
                                np.array([max_det], dtype=np.int32),
                                np.array([1], dtype=np.int32),
                            ),
                            ca.int32,
                        )
                        det_boxes = ca.reshape(
                            ca.gather_nd(top_boxes, ca.reshape(sel_idx, [max_det, 1])),
                            [1, max_det, 4],
                        )
                        det_classes = ca.reshape(
                            ca.gather_along_axis(top_classes, sel_idx, 0), [1, max_det]
                        )
                        det_scores = ca.reshape(
                            ca.gather_along_axis(kept_scores, sel_idx, 0), [1, max_det]
                        )
                        det_num = ca.reshape(
                            ca.reduce_sum(
                                ca.cast(
                                    ca.broadcasting_greater(det_scores, np.float16(0.0)),
                                    ca.float16,
                                ),
                                [1],
                            ),
                            [1],
                        )
                        env[out_ids[0]] = ca.cast(det_boxes, ca.float32)
                        env[out_ids[1]] = ca.cast(det_classes, ca.float32)
                        env[out_ids[2]] = ca.cast(det_scores, ca.float32)
                        env[out_ids[3]] = ca.cast(det_num, ca.float32)
                        for oid in out_ids:
                            is_nchw[oid] = False

                    else:
                        raise NotImplementedError(f"Unsupported TFLite op: {op_name}")

                out_dict = OrderedDict()
                for i, oid in enumerate(out_indices):
                    out_t = sg.Tensors(oid)
                    ov = to_std(oid) if is_cf.get(oid, False) else env[oid]
                    if is_nchw.get(oid, False) and len(shapes_nhwc[oid]) == 4:
                        ov = ca.transpose(ov, np.array([0, 2, 3, 1], dtype=np.uint32))
                    if oid not in skip_output_quant:
                        ov = _quantize_output(ov, _get_tensor_quant(out_t), out_t.Type())
                    name = "output" if len(out_indices) == 1 else f"output_{i}"
                    out_dict[name] = _ops.unwrap_value(ov)
            graph_op.set_outputs_spec_from_dict(out_dict)

        if output_aimodel.exists():
            shutil.rmtree(output_aimodel)
        output_aimodel.parent.mkdir(parents=True, exist_ok=True)
        prog = ca.AIProgram(mod)
        prog.save_asset(output_aimodel)
        if cpu_emb_info is not None:
            emb_out = output_aimodel / "cpu_embeddings.bin"
            _write_cpu_embeddings_bin(emb_out, cpu_emb_info)
            print(
                f"Wrote {emb_out} "
                f"(vocab={cpu_emb_info['vocab_size']}, "
                f"word_dim={cpu_emb_info['word_dim']}, "
                f"segments={cpu_emb_info['num_segments']}, "
                f"hidden_dim={cpu_emb_info['hidden_dim']}, "
                f"seq_len={cpu_emb_info['seq_len']}, "
                f"trigram_order={cpu_emb_info['trigram_order']}, "
                f"mask_add_scale={cpu_emb_info['mask_add_scale']:.4f})"
            )
        print(f"Wrote {output_aimodel}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Convert quantized TFLite model directly to CoreAI .aimodel"
    )
    parser.add_argument("input_tflite", type=Path, help="Input quantized .tflite path")
    parser.add_argument("output_aimodel", type=Path, help="Output .aimodel directory")
    parser.add_argument(
        "--no-symmetric",
        action="store_true",
        help="Disable symmetric W8A8 activation quant/dequant insertion",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=1,
        help="Static batch size to export (replaces leading dim 1 on inputs/activations)",
    )
    parser.add_argument(
        "--in-graph-nms",
        action="store_true",
        help="Keep legacy in-graph Fast NMS for TFLite_Detection_PostProcess instead of 3-output ANE decode + C++ NMS",
    )
    parser.add_argument(
        "--nhwc-output",
        action="store_true",
        help="Keep legacy NHWC output for DEPTH_TO_SPACE graph outputs instead of compact NCHW",
    )
    parser.add_argument(
        "--in-graph-embeddings",
        action="store_true",
        help="Keep MobileBERT embedding GATHER and mask ops in the graph instead of exporting cpu_embeddings.bin",
    )
    args = parser.parse_args()
    convert_tflite_to_coreai(
        args.input_tflite,
        args.output_aimodel,
        symmetric_w8a8=not args.no_symmetric,
        batch_size=args.batch_size,
        in_graph_nms=args.in_graph_nms,
        nhwc_output=args.nhwc_output,
        cpu_embeddings=not args.in_graph_embeddings,
    )


if __name__ == "__main__":
    main()
