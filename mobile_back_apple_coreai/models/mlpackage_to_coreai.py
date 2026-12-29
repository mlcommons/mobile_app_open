#!/usr/bin/env python3
"""Convert a Core ML MLProgram (.mlpackage) directly to an Apple CoreAI .aimodel.

Parses the MLProgram proto/MIL graph using `coremltools` (with `skip_model_load=True`)
and lowers it directly to `coreai.authoring` IR, preserving INT8 affine and LUT
weight compression.
"""

from __future__ import annotations

import argparse
from collections import OrderedDict
import hashlib
from pathlib import Path
import shutil
import struct
from typing import Any

import numpy as np

ca: Any = None
_ops: Any = None
coreai_dialect: Any = None
Location: Any = None
ml_dtypes: Any = None
AuthoringValue: Any = None
ConstantOp: Any = None
DenseResourceElementsAttr: Any = None
IntegerType: Any = None
RankedTensorType: Any = None
_CA_DTYPE: dict[str, Any] = {}


def _ensure_coreai() -> None:
    global ca, _ops, coreai_dialect, Location, ml_dtypes, AuthoringValue
    global ConstantOp, DenseResourceElementsAttr, IntegerType, RankedTensorType, _CA_DTYPE
    if ca is not None:
        return
    import coreai.authoring as _ca
    from coreai.authoring import _ops as _ca_ops
    from coreai._compiler.dialects import coreai as _coreai_dialect
    from coreai._compiler.ir import Location as _Location
    import ml_dtypes as _ml_dtypes

    ca = _ca
    _ops = _ca_ops
    coreai_dialect = _coreai_dialect
    Location = _Location
    ml_dtypes = _ml_dtypes
    try:
        from coreai.authoring.operation import Value as _AuthoringValue
        from coreai._compiler.dialects._coreai_ops_gen import ConstantOp as _ConstantOp
        from coreai._compiler.ir import (
            DenseResourceElementsAttr as _DenseResourceElementsAttr,
            IntegerType as _IntegerType,
            RankedTensorType as _RankedTensorType,
        )

        AuthoringValue = _AuthoringValue
        ConstantOp = _ConstantOp
        DenseResourceElementsAttr = _DenseResourceElementsAttr
        IntegerType = _IntegerType
        RankedTensorType = _RankedTensorType
    except ImportError:
        AuthoringValue = None
        ConstantOp = None
        DenseResourceElementsAttr = None
        IntegerType = None
        RankedTensorType = None
    _CA_DTYPE.update(
        {
            "fp16": ca.float16,
            "fp32": ca.float32,
            "int32": ca.int32,
            "int16": getattr(ca, "int16", None),
            "uint16": getattr(ca, "uint16", None),
            "int64": getattr(ca, "int64", None),
            "int": ca.int32,
            "int8": ca.int8,
            "uint8": ca.uint8,
            "bool": ca.bool_,
            "str": None,
        }
    )

_NP_DTYPE = {
    "fp16": np.float16,
    "fp32": np.float32,
    "int32": np.int32,
    "int16": np.int16,
    "uint16": np.uint16,
    "int64": np.int64,
    "int": np.int32,
    "int8": np.int8,
    "uint8": np.uint8,
    "bool": np.bool_,
}


def _dtype_name(var: Any) -> str:
    dt = var.dtype
    return dt.__name__ if hasattr(dt, "__name__") else str(dt)


def _safe_numpy(val: Any) -> np.ndarray:
    arr = np.asarray(val)
    if arr.dtype.kind in ("U", "S"):
        return arr
    if arr.dtype.name in (
        "float16",
        "float32",
        "int32",
        "int16",
        "uint16",
        "int64",
        "int8",
        "uint8",
        "bool",
    ):
        dt = np.dtype(arr.dtype.name)
    else:
        dt = np.dtype("uint8")
    return np.frombuffer(np.ascontiguousarray(arr, dtype=dt).tobytes(), dtype=dt).reshape(arr.shape).copy()


def _pack_subbyte_lsb(arr_u8: np.ndarray, bits: int) -> np.ndarray:
    """Pack uint8 index values LSB-first into bytes for CoreAI ui2/ui4/ui6 resources."""
    flat = np.ascontiguousarray(arr_u8, dtype=np.uint8).reshape(-1)
    if bits == 4:
        if flat.size % 2 != 0:
            flat = np.pad(flat, (0, 1))
        return np.ascontiguousarray(
            (flat[0::2] | (flat[1::2] << 4)).astype(np.uint8)
        )
    if bits == 6:
        rem = flat.size % 4
        if rem != 0:
            flat = np.pad(flat, (0, 4 - rem))
        g = flat.reshape(-1, 4).astype(np.uint32)
        v = g[:, 0] | (g[:, 1] << 6) | (g[:, 2] << 12) | (g[:, 3] << 18)
        return np.ascontiguousarray(
            np.stack([v & 0xFF, (v >> 8) & 0xFF, (v >> 16) & 0xFF], axis=1)
            .astype(np.uint8)
            .reshape(-1)
        )
    if bits == 2:
        rem = flat.size % 4
        if rem != 0:
            flat = np.pad(flat, (0, 4 - rem))
        g = flat.reshape(-1, 4)
        return np.ascontiguousarray(
            (g[:, 0] | (g[:, 1] << 2) | (g[:, 2] << 4) | (g[:, 3] << 6)).astype(
                np.uint8
            )
        )
    raise ValueError(f"Unsupported bit width: {bits}")


def _prune_dead_ops(ops: list[Any], outputs: list[str]) -> list[Any]:
    needed = set(outputs)
    for _, ins, outs in reversed(ops):
        if any(o[0] in needed for o in outs):
            for v in ins.values():
                if isinstance(v, list):
                    for item in v:
                        if item[0] == "var":
                            needed.add(item[1])
                elif isinstance(v, tuple) and v[0] == "var":
                    needed.add(v[1])
    return [op for op in ops if any(o[0] in needed for o in op[2])]


def _align_up(n: int, align: int = 64) -> int:
    return ((n + align - 1) // align) * align


def _write_cpu_embed_lut_bin(
    out_path: Path, idx: np.ndarray, lut: np.ndarray
) -> dict[str, int]:
    """Write per-row LSB-packed CALUT001 embedding table sidecar binary."""
    vocab_size, hidden_dim = int(idx.shape[0]), int(idx.shape[1])
    lut_2d = np.ascontiguousarray(lut, dtype=np.float16).reshape(lut.shape[0], lut.shape[-2])
    num_groups, num_pal = int(lut_2d.shape[0]), int(lut_2d.shape[1])
    if vocab_size % num_groups != 0:
        raise ValueError(
            f"Embed vocab_size {vocab_size} not divisible by num_groups {num_groups}"
        )
    group_size = vocab_size // num_groups
    bits = {4: 2, 16: 4, 64: 6, 256: 8}.get(num_pal)
    if bits is None:
        raise NotImplementedError(f"Unsupported embed LUT entry count: {num_pal}")

    idx_u8 = np.ascontiguousarray(idx, dtype=np.uint8)
    idx_row_bytes = (hidden_dim * bits + 7) // 8
    if bits == 8:
        packed_rows = idx_u8
    else:
        rows = np.empty((vocab_size, idx_row_bytes), dtype=np.uint8)
        for r in range(vocab_size):
            packed = _pack_subbyte_lsb(idx_u8[r], bits)
            rows[r, : packed.size] = packed[:idx_row_bytes]
        packed_rows = rows

    lut_bytes = lut_2d.nbytes
    lut_offset = 64
    idx_offset = _align_up(lut_offset + lut_bytes, 64)
    header = struct.pack(
        "<8s8I24s",
        b"CALUT001",
        vocab_size,
        hidden_dim,
        group_size,
        bits,
        lut_offset,
        lut_bytes,
        idx_offset,
        idx_row_bytes,
        b"\x00" * 24,
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "wb") as f:
        f.write(header)
        f.write(lut_2d.tobytes())
        pad = idx_offset - (lut_offset + lut_bytes)
        if pad > 0:
            f.write(b"\x00" * pad)
        f.write(packed_rows.tobytes())
    return {
        "vocab_size": vocab_size,
        "hidden_dim": hidden_dim,
        "group_size": group_size,
        "bits": bits,
        "lut_offset": lut_offset,
        "lut_bytes": lut_bytes,
        "idx_offset": idx_offset,
        "idx_row_bytes": idx_row_bytes,
    }


def _offload_large_embed_lut_pass(
    ir: dict[str, Any],
) -> tuple[dict[str, Any], tuple[np.ndarray, np.ndarray] | None]:
    """Detect and offload >=32k-vocab 2D palettized embed_tokens gather to CPU."""
    matches: dict[str, tuple[str, list[int], str, str]] = {}
    embed_pair: tuple[np.ndarray, np.ndarray] | None = None
    for fname, fdata in ir["functions"].items():
        if not any(n == "input_ids" for n, _, _ in fdata["inputs"]):
            return ir, None
        consts = {
            outs[0][0]: ins["val"][1]
            for ot, ins, outs in fdata["ops"]
            if ot == "const"
        }
        lut_ops: dict[str, tuple[str, str]] = {}
        for ot, ins, outs in fdata["ops"]:
            if ot == "constexpr_lut_to_dense":
                idx_ref, lut_ref = ins["indices"], ins["lut"]
                if idx_ref[0] == "var" and lut_ref[0] == "var":
                    lut_ops[outs[0][0]] = (idx_ref[1], lut_ref[1])
        found = None
        for ot, ins, outs in fdata["ops"]:
            if ot != "gather":
                continue
            x_ref = ins.get("x")
            if not x_ref or x_ref[0] != "var" or x_ref[1] not in lut_ops:
                continue
            ax_ref = ins.get("axis")
            ax = 0
            if ax_ref is not None:
                ax_arr = ax_ref[1] if ax_ref[0] == "const" else consts.get(ax_ref[1])
                if ax_arr is not None:
                    ax = int(np.asarray(ax_arr).item())
            if ax != 0:
                continue
            idx_name, lut_name = lut_ops[x_ref[1]]
            idx_arr = consts.get(idx_name)
            lut_arr = consts.get(lut_name)
            if idx_arr is None or lut_arr is None:
                continue
            if idx_arr.ndim != 2 or idx_arr.shape[0] < 32000:
                continue
            num_pal = lut_arr.shape[-2] if lut_arr.ndim >= 3 else -1
            if num_pal not in (16, 64, 256):
                continue
            found = (outs[0][0], list(outs[0][1]), idx_name, lut_name)
            if embed_pair is None:
                embed_pair = (idx_arr, lut_arr)
            break
        if found is None:
            return ir, None
        matches[fname] = found

    if not matches or embed_pair is None:
        return ir, None

    new_funcs = OrderedDict()
    for fname, fdata in ir["functions"].items():
        g_out, g_shape, _, _ = matches[fname]
        new_inputs = [
            ("hidden", g_shape, "fp16") if n == "input_ids" else (n, sh, dt)
            for n, sh, dt in fdata["inputs"]
        ]
        new_ops = []
        for ot, ins, outs in fdata["ops"]:
            if outs[0][0] == g_out:
                continue
            remapped_ins: dict[str, Any] = {}
            for k, v in ins.items():
                if isinstance(v, list):
                    remapped_ins[k] = [
                        ("var", "hidden") if item == ("var", g_out) else item
                        for item in v
                    ]
                elif v == ("var", g_out):
                    remapped_ins[k] = ("var", "hidden")
                else:
                    remapped_ins[k] = v
            new_ops.append((ot, remapped_ins, outs))
        new_outputs = ["hidden" if o == g_out else o for o in fdata["outputs"]]
        new_ops = _prune_dead_ops(new_ops, new_outputs)
        new_funcs[fname] = {
            "inputs": new_inputs,
            "ops": new_ops,
            "outputs": new_outputs,
        }
    return {"functions": new_funcs}, embed_pair


def _rewrite_last_pos_mask_pass(ir: dict[str, Any]) -> dict[str, Any]:
    """Replace dynamic last_pos gather([1,C,1,T], axis=3) with fp16 mask * x + reduce_sum."""
    new_funcs = OrderedDict()
    for fname, fdata in ir["functions"].items():
        lp_in = next(
            ((n, sh, dt) for n, sh, dt in fdata["inputs"] if n == "last_pos"),
            None,
        )
        if lp_in is None or list(lp_in[1]) != [1]:
            new_funcs[fname] = fdata
            continue
        consts = {
            outs[0][0]: ins["val"][1]
            for ot, ins, outs in fdata["ops"]
            if ot == "const"
        }
        # Track vars derived from last_pos
        from_lp = {"last_pos"}
        for ot, ins, outs in fdata["ops"]:
            if ot == "const":
                continue
            if any(
                (v[0] == "var" and v[1] in from_lp)
                for v in ins.values()
                if isinstance(v, tuple)
            ):
                from_lp.add(outs[0][0])

        var_shapes = {n: list(sh) for n, sh, _ in fdata["inputs"]}
        rewrote = False
        seq_len = 0
        ops_new = []
        for ot, ins, outs in fdata["ops"]:
            if (
                not rewrote
                and ot == "gather"
                and ins.get("indices", (None, None))[0] == "var"
                and ins["indices"][1] in from_lp
            ):
                ax_ref = ins.get("axis")
                ax = 0
                if ax_ref is not None:
                    ax_arr = ax_ref[1] if ax_ref[0] == "const" else consts.get(ax_ref[1])
                    if ax_arr is not None:
                        ax = int(np.asarray(ax_arr).item())
                oshape = list(outs[0][1])
                if ax == 3 and len(oshape) == 4 and oshape[3] == 1:
                    x_ref = ins["x"]
                    x_shape = var_shapes.get(x_ref[1]) if x_ref[0] == "var" else None
                    if x_shape is not None and len(x_shape) == 4:
                        seq_len = x_shape[3]
                        oname = outs[0][0]
                        masked_name = f"{oname}_last_pos_masked"
                        ops_new.append(
                            (
                                "mul",
                                {"x": x_ref, "y": ("var", "last_pos_mask")},
                                [(masked_name, x_shape, outs[0][2])],
                            )
                        )
                        var_shapes[masked_name] = list(x_shape)
                        ops_new.append(
                            (
                                "reduce_sum",
                                {
                                    "x": ("var", masked_name),
                                    "axes": ("const", np.array([3], dtype=np.int32)),
                                    "keep_dims": ("const", np.array(True)),
                                },
                                outs,
                            )
                        )
                        for po in outs:
                            var_shapes[po[0]] = list(po[1])
                        rewrote = True
                        continue
            ops_new.append((ot, ins, outs))
            for po in outs:
                var_shapes[po[0]] = list(po[1])

        if not rewrote:
            new_funcs[fname] = fdata
            continue
        new_inputs = [
            ("last_pos_mask", [1, 1, 1, seq_len], "fp16")
            if n == "last_pos"
            else (n, sh, dt)
            for n, sh, dt in fdata["inputs"]
        ]
        ops_pruned = _prune_dead_ops(ops_new, fdata["outputs"])
        new_funcs[fname] = {
            "inputs": new_inputs,
            "ops": ops_pruned,
            "outputs": fdata["outputs"],
        }
    return {"functions": new_funcs}


def _to_ca_const(arr: np.ndarray) -> ca.func.Value:
    if arr.dtype == np.int64:
        arr = arr.astype(np.int32)
    return ca.constant.constant(arr)


def _norm_axes(axes: list[int], rank: int) -> list[int]:
    return [a + rank if a < 0 else a for a in axes]


def _get_shape(val: ca.func.Value) -> list[int]:
    return [int(d) for d in val.type.shape]


def _align_broadcast(a: ca.func.Value, b: ca.func.Value) -> tuple[ca.func.Value, ca.func.Value]:
    sa, sb = _get_shape(a), _get_shape(b)
    if len(sa) == 0 or len(sb) == 0 or len(sa) == len(sb):
        return a, b
    if len(sa) < len(sb):
        a = ca.reshape(a, [1] * (len(sb) - len(sa)) + sa)
    else:
        b = ca.reshape(b, [1] * (len(sa) - len(sb)) + sb)
    return a, b


def extract_mil_ir(mlpackage_path: Path) -> dict[str, Any]:
    """Load an .mlpackage with skip_model_load=True and extract its MIL IR."""
    import coremltools as ct
    from coremltools.converters.mil.frontend.milproto.load import load as milproto_load

    mlm = ct.models.MLModel(str(mlpackage_path), skip_model_load=True)
    spec = mlm.get_spec()
    prog = milproto_load(
        spec,
        specification_version=spec.specificationVersion,
        file_weights_dir=mlm.weights_dir,
    )
    ir: dict[str, Any] = {"functions": OrderedDict()}
    for fname, fn in prog.functions.items():
        f_inputs = [
            (name, list(var.shape), _dtype_name(var)) for name, var in fn.inputs.items()
        ]
        ops_list = []
        for op in fn.operations:
            ins: dict[str, Any] = {}
            if op.op_type == "const":
                ins["val"] = ("const", _safe_numpy(op.outputs[0].val))
            else:
                for k, v in op.inputs.items():
                    if isinstance(v, (list, tuple)):
                        ins[k] = [("var", x.name) for x in v]
                    elif v.op is None and v.val is not None:
                        ins[k] = ("const", _safe_numpy(v.val))
                    else:
                        ins[k] = ("var", v.name)
            outs = [(o.name, list(o.shape), _dtype_name(o)) for o in op.outputs]
            ops_list.append((op.op_type, ins, outs))
        ir["functions"][fname] = {
            "inputs": f_inputs,
            "ops": ops_list,
            "outputs": [o.name for o in fn.outputs],
        }
    return ir


def build_coreai_from_ir(
    ir: dict[str, Any],
    output_aimodel: Path,
    *,
    offload_large_embed_lut: bool = True,
    rewrite_last_pos_mask: bool = True,
) -> None:
    """Lower an extracted MIL IR dict into a CoreAI .aimodel directory."""
    _ensure_coreai()
    embed_pair: tuple[np.ndarray, np.ndarray] | None = None
    if offload_large_embed_lut:
        ir, embed_pair = _offload_large_embed_lut_pass(ir)
    if rewrite_last_pos_mask:
        ir = _rewrite_last_pos_mask_pass(ir)

    shared_attrs: dict[tuple[Any, ...], Any] = {}

    def _run_build() -> None:
        mod = ca.Module.create()
        with mod:
            for fname, fdata in ir["functions"].items():
                in_names = [n for n, _, _ in fdata["inputs"]]
                in_types = [
                    ca.TensorType(tuple(s), _CA_DTYPE[dt])._to_mlir()
                    for _, s, dt in fdata["inputs"]
                ]
                graph_op = coreai_dialect.GraphOp(
                    name=fname,
                    input_types=in_types,
                    result_types=[],
                    input_names=in_names,
                    loc=Location.unknown(),
                )
                with graph_op.block:
                    env: dict[str, ca.func.Value] = {}
                    const_vals: dict[str, np.ndarray] = {}
                    for i, (n, _, _) in enumerate(fdata["inputs"]):
                        env[n] = graph_op.arguments[i]

                    def get_v(inp: tuple[str, Any]) -> ca.func.Value:
                        kind, val = inp
                        if kind == "const":
                            return _to_ca_const(val)
                        return env[val]

                    def get_c(inp: tuple[str, Any]) -> np.ndarray:
                        kind, val = inp
                        if kind == "const":
                            return val
                        return const_vals[val]

                    for op_type, ins, outs in fdata["ops"]:
                        oname, oshape, odtype = outs[0]

                        if op_type == "const":
                            arr = ins["val"][1]
                            const_vals[oname] = arr
                            if arr.dtype.kind not in ("U", "S", "O"):
                                env[oname] = _to_ca_const(arr)
                            continue

                        elif op_type == "cast":
                            x = get_v(ins["x"])
                            dt = str(get_c(ins["dtype"]))
                            env[oname] = ca.cast(x, _CA_DTYPE[dt])

                        elif op_type == "add":
                            a, b = _align_broadcast(get_v(ins["x"]), get_v(ins["y"]))
                            env[oname] = ca.broadcasting_add(a, b)

                        elif op_type == "sub":
                            a, b = _align_broadcast(get_v(ins["x"]), get_v(ins["y"]))
                            env[oname] = ca.broadcasting_sub(a, b)

                        elif op_type == "mul":
                            a, b = _align_broadcast(get_v(ins["x"]), get_v(ins["y"]))
                            env[oname] = ca.broadcasting_mul(a, b)

                        elif op_type == "real_div":
                            a, b = _align_broadcast(get_v(ins["x"]), get_v(ins["y"]))
                            env[oname] = ca.broadcasting_divide(a, b)

                        elif op_type == "square":
                            x = get_v(ins["x"])
                            env[oname] = ca.mul(x, x)

                        elif op_type == "pow":
                            a, b = _align_broadcast(get_v(ins["x"]), get_v(ins["y"]))
                            env[oname] = ca.broadcasting_pow(a, b)

                        elif op_type == "sqrt":
                            env[oname] = ca.sqrt(get_v(ins["x"]))

                        elif op_type == "rsqrt":
                            env[oname] = ca.rsqrt(get_v(ins["x"]))

                        elif op_type == "sin":
                            env[oname] = ca.sin(get_v(ins["x"]))

                        elif op_type == "cos":
                            env[oname] = ca.cos(get_v(ins["x"]))

                        elif op_type == "silu":
                            env[oname] = ca.silu(get_v(ins["x"]))

                        elif op_type == "gelu":
                            env[oname] = ca.gelu(get_v(ins["x"]))

                        elif op_type == "sigmoid":
                            env[oname] = ca.sigmoid(get_v(ins["x"]))

                        elif op_type == "softmax":
                            ax = int(get_c(ins["axis"])) if "axis" in ins else -1
                            env[oname] = ca.softmax(get_v(ins["x"]), ax)

                        elif op_type == "greater_equal":
                            a, b = _align_broadcast(get_v(ins["x"]), get_v(ins["y"]))
                            env[oname] = ca.broadcasting_or(
                                ca.broadcasting_greater(a, b),
                                ca.broadcasting_equal(a, b),
                            )

                        elif op_type == "select":
                            env[oname] = ca.broadcasting_where(
                                get_v(ins["cond"]), get_v(ins["a"]), get_v(ins["b"])
                            )

                        elif op_type == "reduce_sum":
                            x = get_v(ins["x"])
                            axes = _norm_axes(
                                [int(a) for a in np.atleast_1d(get_c(ins["axes"]))],
                                len(_get_shape(x)),
                            )
                            keep = (
                                bool(np.asarray(get_c(ins["keep_dims"])).item())
                                if "keep_dims" in ins
                                else True
                            )
                            y = ca.reduce_sum(x, np.array(axes, dtype=np.int32))
                            if not keep:
                                y = ca.reshape(y, [int(d) for d in oshape])
                            env[oname] = y

                        elif op_type == "reduce_mean":
                            x = get_v(ins["x"])
                            axes = _norm_axes(
                                [int(a) for a in np.atleast_1d(get_c(ins["axes"]))],
                                len(_get_shape(x)),
                            )
                            keep = (
                                bool(get_c(ins["keep_dims"]))
                                if "keep_dims" in ins
                                else False
                            )
                            y = ca.reduce_mean(x, axes)
                            if not keep:
                                y = ca.reshape(y, [int(d) for d in oshape])
                            env[oname] = y

                        elif op_type == "reduce_argmax":
                            x = get_v(ins["x"])
                            ax = int(get_c(ins["axis"]))
                            if ax < 0:
                                ax += len(_get_shape(x))
                            keep = (
                                bool(get_c(ins["keep_dims"]))
                                if "keep_dims" in ins
                                else False
                            )
                            y = ca.argmax(x, ax)
                            if keep:
                                y = ca.reshape(y, [int(d) for d in oshape])
                            env[oname] = ca.cast(y, _CA_DTYPE[odtype])

                        elif op_type in ("reshape", "expand_dims", "squeeze"):
                            env[oname] = ca.reshape(
                                get_v(ins["x"]), [int(d) for d in oshape]
                            )

                        elif op_type == "transpose":
                            x_t = get_v(ins["x"])
                            r = len(_get_shape(x_t))
                            perm_raw = np.asarray(
                                get_c(ins["perm"]), dtype=np.int32
                            ).flatten()
                            perm = np.array(
                                [int(p) + r if int(p) < 0 else int(p) for p in perm_raw],
                                dtype=np.uint32,
                            )
                            env[oname] = ca.transpose(x_t, perm)

                        elif op_type == "tile":
                            reps = np.asarray(
                                get_c(ins["reps"]), dtype=np.uint32
                            ).flatten()
                            env[oname] = ca.tile(get_v(ins["x"]), reps)

                        elif op_type == "concat":
                            ax = int(get_c(ins["axis"]))
                            vals = [get_v(v) for v in ins["values"]]
                            if ax < 0:
                                ax += len(_get_shape(vals[0]))
                            env[oname] = ca.concat(ax, vals)

                        elif op_type == "stack":
                            ax = int(get_c(ins["axis"]))
                            vals = [get_v(v) for v in ins["values"]]
                            s = _get_shape(vals[0])
                            if ax < 0:
                                ax += len(s) + 1
                            ex_shape = s[:ax] + [1] + s[ax:]
                            env[oname] = ca.concat(
                                ax, [ca.reshape(v, ex_shape) for v in vals]
                            )

                        elif op_type == "split":
                            x = get_v(ins["x"])
                            ax = int(get_c(ins["axis"]))
                            if ax < 0:
                                ax += len(_get_shape(x))
                            if "split_sizes" in ins:
                                sizes = np.asarray(
                                    get_c(ins["split_sizes"]), dtype=np.uint32
                                ).flatten()
                            else:
                                n = int(get_c(ins["num_splits"]))
                                dim = _get_shape(x)[ax]
                                sizes = np.full((n,), dim // n, dtype=np.uint32)
                            parts = ca.split(x, sizes, ax)
                            for idx, (pn, _, _) in enumerate(outs):
                                env[pn] = parts[idx]

                        elif op_type == "slice_by_index":
                            x = get_v(ins["x"])
                            xs = _get_shape(x)
                            begin = np.asarray(
                                get_c(ins["begin"]), dtype=np.int32
                            ).flatten().copy()
                            end = np.asarray(
                                get_c(ins["end"]), dtype=np.int32
                            ).flatten().copy()
                            stride = (
                                np.asarray(get_c(ins["stride"]), dtype=np.int32).flatten()
                                if "stride" in ins
                                else np.ones_like(begin)
                            )
                            bm = (
                                np.asarray(
                                    get_c(ins["begin_mask"]), dtype=np.bool_
                                ).flatten()
                                if "begin_mask" in ins
                                else np.zeros(len(xs), dtype=bool)
                            )
                            em = (
                                np.asarray(
                                    get_c(ins["end_mask"]), dtype=np.bool_
                                ).flatten()
                                if "end_mask" in ins
                                else np.zeros(len(xs), dtype=bool)
                            )
                            sm = (
                                np.asarray(
                                    get_c(ins["squeeze_mask"]), dtype=np.bool_
                                ).flatten()
                                if "squeeze_mask" in ins
                                else np.zeros(len(xs), dtype=bool)
                            )
                            for d in range(len(xs)):
                                if bm[d]:
                                    begin[d] = 0
                                elif begin[d] < 0:
                                    begin[d] += xs[d]
                                if em[d]:
                                    end[d] = xs[d]
                                elif end[d] < 0:
                                    end[d] += xs[d]
                                if sm[d]:
                                    end[d] = begin[d] + 1
                            y = ca.slice_(x, begin, end, stride)
                            if sm.any():
                                y = ca.reshape(y, [int(d) for d in oshape])
                            env[oname] = y

                        elif op_type == "gather":
                            ax = int(get_c(ins["axis"])) if "axis" in ins else 0
                            x = get_v(ins["x"])
                            idx = ca.cast(get_v(ins["indices"]), ca.int32)
                            xs, is_ = _get_shape(x), _get_shape(idx)
                            if ax < 0:
                                ax += len(xs)
                            if ax == 0:
                                env[oname] = ca.gather_nd(x, ca.reshape(idx, is_ + [1]))
                            else:
                                rank = len(xs)
                                perm_to_front = [ax] + [d for d in range(rank) if d != ax]
                                x_t = ca.transpose(
                                    x, np.array(perm_to_front, dtype=np.uint32)
                                )
                                g = ca.gather_nd(x_t, ca.reshape(idx, is_ + [1]))
                                n_idx = len(is_)
                                perm_back = (
                                    list(range(n_idx, n_idx + ax))
                                    + list(range(n_idx))
                                    + list(range(n_idx + ax, n_idx + rank - 1))
                                )
                                env[oname] = (
                                    ca.transpose(
                                        g, np.array(perm_back, dtype=np.uint32)
                                    )
                                    if perm_back != list(range(len(perm_back)))
                                    else g
                                )

                        elif op_type == "gather_nd":
                            bd = int(get_c(ins["batch_dims"])) if "batch_dims" in ins else 0
                            if bd != 0:
                                raise NotImplementedError(f"gather_nd batch_dims={bd}")
                            env[oname] = ca.gather_nd(
                                get_v(ins["x"]), ca.cast(get_v(ins["indices"]), ca.int32)
                            )

                        elif op_type == "conv":
                            x = get_v(ins["x"])
                            w = get_v(ins["weight"])
                            strides = (
                                [int(s) for s in np.atleast_1d(get_c(ins["strides"]))]
                                if "strides" in ins
                                else [1, 1]
                            )
                            dilations = (
                                [int(d) for d in np.atleast_1d(get_c(ins["dilations"]))]
                                if "dilations" in ins
                                else [1, 1]
                            )
                            groups = int(get_c(ins["groups"])) if "groups" in ins else 1
                            pad_type = (
                                str(get_c(ins["pad_type"])) if "pad_type" in ins else "valid"
                            )
                            if pad_type == "custom":
                                pads = np.asarray(
                                    get_c(ins["pad"]), dtype=np.uint32
                                ).flatten()
                                if pads.any():
                                    p_arg = np.array(
                                        [0, 0, 0, 0, pads[0], pads[1], pads[2], pads[3]],
                                        dtype=np.uint32,
                                    )
                                    x = ca.pad(
                                        x, p_arg, np.array(0.0, dtype=_NP_DTYPE[odtype])
                                    )
                            elif pad_type == "same":
                                xs = _get_shape(x)
                                ws = _get_shape(w)
                                oh = (xs[2] + strides[0] - 1) // strides[0]
                                ow = (xs[3] + strides[1] - 1) // strides[1]
                                eh = dilations[0] * (ws[2] - 1) + 1
                                ew = dilations[1] * (ws[3] - 1) + 1
                                ph = max(0, (oh - 1) * strides[0] + eh - xs[2])
                                pw = max(0, (ow - 1) * strides[1] + ew - xs[3])
                                if ph or pw:
                                    p_arg = np.array(
                                        [
                                            0,
                                            0,
                                            0,
                                            0,
                                            ph // 2,
                                            ph - ph // 2,
                                            pw // 2,
                                            pw - pw // 2,
                                        ],
                                        dtype=np.uint32,
                                    )
                                    x = ca.pad(
                                        x, p_arg, np.array(0.0, dtype=_NP_DTYPE[odtype])
                                    )
                            y = ca.conv2d(x, w, strides, dilations, groups)
                            if "bias" in ins:
                                b = get_v(ins["bias"])
                                bs = _get_shape(b)
                                y = ca.broadcasting_add(y, ca.reshape(b, [1, bs[0], 1, 1]))
                            env[oname] = y

                        elif op_type == "linear":
                            x = get_v(ins["x"])
                            w = ca.transpose(
                                get_v(ins["weight"]), np.array([1, 0], dtype=np.uint32)
                            )
                            xs = _get_shape(x)
                            if len(xs) > 2:
                                m_dim = int(np.prod(xs[:-1]))
                                y = ca.batch_matmul(ca.reshape(x, [m_dim, xs[-1]]), w)
                                y = ca.reshape(y, [int(d) for d in oshape])
                            else:
                                y = ca.batch_matmul(x, w)
                            if "bias" in ins:
                                y = ca.broadcasting_add(y, get_v(ins["bias"]))
                            env[oname] = y

                        elif op_type == "matmul":
                            x = get_v(ins["x"])
                            y = get_v(ins["y"])
                            if "transpose_x" in ins and bool(get_c(ins["transpose_x"])):
                                r = len(_get_shape(x))
                                perm = list(range(r - 2)) + [r - 1, r - 2]
                                x = ca.transpose(x, np.array(perm, dtype=np.uint32))
                            if "transpose_y" in ins and bool(get_c(ins["transpose_y"])):
                                r = len(_get_shape(y))
                                perm = list(range(r - 2)) + [r - 1, r - 2]
                                y = ca.transpose(y, np.array(perm, dtype=np.uint32))
                            env[oname] = ca.batch_matmul(x, y)

                        elif op_type == "einsum":
                            eq = str(get_c(ins["equation"]))
                            a, b = get_v(ins["values"][0]), get_v(ins["values"][1])
                            sa, sb = _get_shape(a), _get_shape(b)
                            if eq in ("bchk,bkhq->bchq", "bkhc,bchq->bkhq"):
                                mm = ca.batch_matmul(
                                    ca.reshape(a, [sa[0], sa[1], sa[3]]),
                                    ca.reshape(b, [sb[0], sb[1], sb[3]]),
                                )
                                env[oname] = ca.reshape(mm, [int(d) for d in oshape])
                            else:
                                raise NotImplementedError(f"Unsupported einsum: {eq}")

                        elif op_type == "batch_norm":
                            x = get_v(ins["x"])
                            mean = get_c(ins["mean"]).astype(np.float32)
                            var = get_c(ins["variance"]).astype(np.float32)
                            gamma = (
                                get_c(ins["gamma"]).astype(np.float32)
                                if "gamma" in ins
                                else np.ones_like(mean)
                            )
                            beta = (
                                get_c(ins["beta"]).astype(np.float32)
                                if "beta" in ins
                                else np.zeros_like(mean)
                            )
                            eps = float(get_c(ins["epsilon"])) if "epsilon" in ins else 1e-5
                            c = mean.shape[0]
                            inv_std = 1.0 / np.sqrt(var + eps)
                            scale = (gamma * inv_std).astype(_NP_DTYPE[odtype]).reshape(1, c, 1, 1)
                            bias = (
                                (beta - mean * gamma * inv_std)
                                .astype(_NP_DTYPE[odtype])
                                .reshape(1, c, 1, 1)
                            )
                            env[oname] = ca.broadcasting_add(
                                ca.broadcasting_mul(x, scale), bias
                            )

                        elif op_type == "layer_norm":
                            x = get_v(ins["x"])
                            xs = _get_shape(x)
                            axes = _norm_axes(
                                [int(a) for a in np.atleast_1d(get_c(ins["axes"]))],
                                len(xs),
                            )
                            eps = float(get_c(ins["epsilon"])) if "epsilon" in ins else 1e-5
                            mean = ca.reduce_mean(x, axes)
                            diff = ca.broadcasting_sub(x, mean)
                            var = ca.reduce_mean(ca.mul(diff, diff), axes)
                            inv_std = ca.rsqrt(
                                ca.broadcasting_add(
                                    var, np.array(eps, dtype=_NP_DTYPE[odtype])
                                )
                            )
                            y = ca.broadcasting_mul(diff, inv_std)
                            if "gamma" in ins:
                                g_arr = get_c(ins["gamma"]).astype(_NP_DTYPE[odtype])
                                g_shape = [
                                    xs[ax] if ax in axes else 1 for ax in range(len(xs))
                                ]
                                y = ca.broadcasting_mul(y, g_arr.reshape(g_shape))
                            if "beta" in ins:
                                b_arr = get_c(ins["beta"]).astype(_NP_DTYPE[odtype])
                                b_shape = [
                                    xs[ax] if ax in axes else 1 for ax in range(len(xs))
                                ]
                                y = ca.broadcasting_add(y, b_arr.reshape(b_shape))
                            env[oname] = y

                        elif op_type == "upsample_nearest_neighbor":
                            x = get_v(ins["x"])
                            sh = float(get_c(ins["scale_factor_height"]))
                            sw = float(get_c(ins["scale_factor_width"]))
                            env[oname] = ca.interpolate(
                                x,
                                [int(d) for d in oshape],
                                [1.0, 1.0, sh, sw],
                                [0.0, 0.0, 0.0, 0.0],
                                "nearest_neighbor",
                            )

                        elif op_type == "constexpr_affine_dequantize":
                            qdata = get_c(ins["quantized_data"])
                            zp = get_c(ins["zero_point"])
                            scale = get_c(ins["scale"])
                            axis = int(get_c(ins["axis"]))
                            n_ch = qdata.shape[axis]
                            if zp.ndim == 0:
                                zp = np.full((n_ch,), zp.item(), dtype=qdata.dtype)
                            if scale.ndim == 0:
                                scale = np.full((n_ch,), scale.item(), dtype=np.float16)
                            zp_f16 = np.zeros_like(scale, dtype=np.float16)
                            env[oname] = ca.dequantize(
                                qdata,
                                scale.astype(np.float16),
                                zp.astype(qdata.dtype),
                                zp_f16,
                                axis,
                            )

                        elif op_type == "constexpr_lut_to_dense":
                            idx = get_c(ins["indices"])
                            lut = get_c(ins["lut"])
                            k = idx.ndim
                            num_pal = lut.shape[-2]
                            while lut.ndim < k + 2:
                                lut = np.expand_dims(lut, axis=-3)
                            lut_f16 = np.ascontiguousarray(lut, dtype=np.float16)
                            if DenseResourceElementsAttr is not None:
                                if num_pal in (4, 16, 64):
                                    bits = {4: 2, 16: 4, 64: 6}[num_pal]
                                    packed = _pack_subbyte_lsb(idx, bits)
                                    key = (
                                        "ui",
                                        bits,
                                        tuple(idx.shape),
                                        hashlib.sha256(packed.tobytes()).hexdigest()[:16],
                                    )
                                    if key not in shared_attrs:
                                        tt = RankedTensorType.get(
                                            list(idx.shape), IntegerType.get_unsigned(bits)
                                        )
                                        shared_attrs[key] = (
                                            DenseResourceElementsAttr.get_from_buffer(
                                                packed,
                                                f"lut_idx_{len(shared_attrs)}",
                                                tt,
                                            )
                                        )
                                    idx_val = AuthoringValue._from_mlir(
                                        ConstantOp(
                                            value=shared_attrs[key],
                                            loc=Location.unknown(),
                                        ).result
                                    )
                                elif num_pal == 256:
                                    idx_u8 = np.ascontiguousarray(idx, dtype=np.uint8)
                                    key = (
                                        "u8",
                                        8,
                                        tuple(idx.shape),
                                        hashlib.sha256(idx_u8.tobytes()).hexdigest()[:16],
                                    )
                                    if key not in shared_attrs:
                                        tt = RankedTensorType.get(
                                            list(idx.shape), IntegerType.get_unsigned(8)
                                        )
                                        shared_attrs[key] = (
                                            DenseResourceElementsAttr.get_from_buffer(
                                                idx_u8,
                                                f"lut_idx_{len(shared_attrs)}",
                                                tt,
                                            )
                                        )
                                    idx_val = AuthoringValue._from_mlir(
                                        ConstantOp(
                                            value=shared_attrs[key],
                                            loc=Location.unknown(),
                                        ).result
                                    )
                                else:
                                    raise NotImplementedError(
                                        f"Unsupported LUT entry count: {num_pal}"
                                    )
                                lkey = (
                                    "lut",
                                    tuple(lut_f16.shape),
                                    hashlib.sha256(lut_f16.tobytes()).hexdigest()[:16],
                                )
                                if lkey not in shared_attrs:
                                    ltt = ca.TensorType(
                                        tuple(lut_f16.shape), ca.float16
                                    )._to_mlir()
                                    shared_attrs[lkey] = (
                                        DenseResourceElementsAttr.get_from_buffer(
                                            lut_f16,
                                            f"lut_tbl_{len(shared_attrs)}",
                                            ltt,
                                        )
                                    )
                                lut_val = AuthoringValue._from_mlir(
                                    ConstantOp(
                                        value=shared_attrs[lkey],
                                        loc=Location.unknown(),
                                    ).result
                                )
                                env[oname] = ca.lut_to_dense(
                                    idx_val, lut_val, np.int16(0)
                                )
                            else:
                                if num_pal == 16:
                                    idx_cast = idx.astype(ml_dtypes.uint4)
                                elif num_pal == 4:
                                    idx_cast = idx.astype(ml_dtypes.uint2)
                                elif num_pal == 64:
                                    pad_w = [(0, 0)] * (lut_f16.ndim - 2) + [
                                        (0, 256 - 64),
                                        (0, 0),
                                    ]
                                    lut_f16 = np.pad(lut_f16, pad_w, mode="constant")
                                    idx_cast = idx.astype(np.uint8)
                                elif num_pal == 256:
                                    idx_cast = idx.astype(np.uint8)
                                else:
                                    raise NotImplementedError(
                                        f"Unsupported LUT entry count: {num_pal}"
                                    )
                                env[oname] = ca.lut_to_dense(
                                    ca.constant.constant(idx_cast),
                                    ca.constant.constant(lut_f16),
                                    np.int16(0),
                                )

                        else:
                            raise NotImplementedError(f"Unsupported MIL op: {op_type}")

                    out_dict = OrderedDict()
                    for out_name in fdata["outputs"]:
                        out_dict[out_name] = _ops.unwrap_value(env[out_name])
                    graph_op.set_outputs_spec_from_dict(out_dict)

        if output_aimodel.exists():
            shutil.rmtree(output_aimodel)
        output_aimodel.parent.mkdir(parents=True, exist_ok=True)
        ca.AIProgram(mod).save_asset(output_aimodel)
        if embed_pair is not None:
            meta = _write_cpu_embed_lut_bin(
                output_aimodel / "cpu_embed_lut.bin", embed_pair[0], embed_pair[1]
            )
            print(
                f"Wrote {output_aimodel / 'cpu_embed_lut.bin'} "
                f"(vocab={meta['vocab_size']}, hidden={meta['hidden_dim']}, "
                f"group={meta['group_size']}, bits={meta['bits']})"
            )
        print(f"Wrote {output_aimodel}")

    with ca.Context():
        loc_ctx = Location.unknown()
        if hasattr(loc_ctx, "__enter__"):
            with loc_ctx:
                _run_build()
        else:
            _run_build()


def convert_mlpackage_to_coreai(
    mlpackage_path: Path,
    output_aimodel: Path,
    *,
    offload_large_embed_lut: bool = True,
    rewrite_last_pos_mask: bool = True,
) -> None:
    ir = extract_mil_ir(mlpackage_path)
    build_coreai_from_ir(
        ir,
        output_aimodel,
        offload_large_embed_lut=offload_large_embed_lut,
        rewrite_last_pos_mask=rewrite_last_pos_mask,
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Convert a Core ML .mlpackage to a CoreAI .aimodel bundle"
    )
    parser.add_argument("input_mlpackage", type=Path, help="Input .mlpackage path")
    parser.add_argument("output_aimodel", type=Path, help="Output .aimodel path")
    parser.add_argument(
        "--in-graph-embeddings",
        action="store_true",
        help="Keep large (>=32k vocab) palettized embed_tokens inside the graph",
    )
    parser.add_argument(
        "--keep-last-pos-gather",
        action="store_true",
        help="Keep dynamic last_pos gather instead of rewriting to fp16 last_pos_mask",
    )
    args = parser.parse_args()
    convert_mlpackage_to_coreai(
        args.input_mlpackage,
        args.output_aimodel,
        offload_large_embed_lut=not args.in_graph_embeddings,
        rewrite_last_pos_mask=not args.keep_last_pos_gather,
    )


if __name__ == "__main__":
    main()
