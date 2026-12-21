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
"""Unit tests for gptq_lut_quantize Cholesky damping fallback."""

import importlib
import os
import sys
import types
import unittest
from unittest.mock import patch

import torch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Stub optional runtime dependencies when only PyTorch is installed in the test env.
for _mod_name in (
    "pyarrow",
    "pyarrow.parquet",
    "huggingface_hub",
    "tokenizers",
    "coremltools",
    "coremltools.converters",
    "coremltools.converters.mil",
    "coremltools.converters.mil.frontend",
    "coremltools.converters.mil.frontend.torch",
    "coremltools.converters.mil.frontend.torch.ops",
    "safetensors",
    "safetensors.torch",
):
    try:
        importlib.import_module(_mod_name)
    except ImportError:
        _stub = types.ModuleType(_mod_name)
        if _mod_name == "huggingface_hub":
            _stub.hf_hub_download = None
        elif _mod_name == "tokenizers":
            _stub.Tokenizer = None
        elif _mod_name == "safetensors.torch":
            _stub.load_file = None
        elif _mod_name == "coremltools.converters.mil":
            _stub.Builder = None
        elif _mod_name == "coremltools.converters.mil.frontend.torch.ops":
            _stub._cast = None
        sys.modules[_mod_name] = _stub

import quantize_gptq_lut as qm


class TestGptqLutQuantize(unittest.TestCase):
    """Tests for gptq_lut_quantize() and its Cholesky damping fallback."""

    def setUp(self):
        torch.manual_seed(0)
        self.rows = 32
        self.cols = 16
        self.group_size = 16
        self.w = torch.randn(self.rows, self.cols)
        x = torch.randn(64, self.cols)
        self.h = (2.0 / 64.0) * (x.T @ x)
        self.damp = 0.01 * torch.mean(torch.diag(self.h))
        self.diag = torch.arange(self.cols)

    def _expected_damped_inv(self, damp_mult):
        h_exp = self.h.clone()
        h_exp[self.diag, self.diag] += damp_mult * self.damp
        return torch.linalg.inv(h_exp)

    def test_normal_spd_hessian(self):
        for nbits in (4, 6):
            q = qm.gptq_lut_quantize(
                self.w, self.h, nbits=nbits, group_size=self.group_size, dev="cpu"
            )
            self.assertEqual(q.dtype, torch.float16)
            self.assertEqual(q.shape, self.w.shape)
            self.assertTrue(torch.isfinite(q).all())
            for g in range(self.rows // self.group_size):
                grp = q[g * self.group_size : (g + 1) * self.group_size]
                self.assertLessEqual(grp.unique().numel(), 1 << nbits)

        # Verify dead column (diag(H) == 0) is handled without NaNs or Cholesky failure.
        h_dead = self.h.clone()
        h_dead[3, :] = 0.0
        h_dead[:, 3] = 0.0
        q_dead = qm.gptq_lut_quantize(
            self.w, h_dead, nbits=4, group_size=self.group_size, dev="cpu"
        )
        self.assertEqual(q_dead.dtype, torch.float16)
        self.assertTrue(torch.isfinite(q_dead).all())

    def test_upper_cholesky_failure_preserves_hessian(self):
        orig_chol = torch.linalg.cholesky
        calls = {"upper": 0}
        captured = {}

        def fail_first_upper(mat, *, upper=False, **kwargs):
            if upper:
                calls["upper"] += 1
                if calls["upper"] == 1:
                    raise RuntimeError("simulated non-SPD inverse")
            res = orig_chol(mat, upper=upper, **kwargs)
            if upper:
                captured["h_inv"] = res.clone()
            return res

        with patch.object(torch.linalg, "cholesky", side_effect=fail_first_upper):
            q = qm.gptq_lut_quantize(
                self.w, self.h, nbits=4, group_size=self.group_size, dev="cpu"
            )

        self.assertEqual(calls["upper"], 2)
        self.assertTrue(torch.isfinite(q).all())
        reconstructed_inv = captured["h_inv"].T @ captured["h_inv"]
        err = (reconstructed_inv - self._expected_damped_inv(11.0)).abs().max().item()
        self.assertLess(err, 1e-5)

    def test_cholesky_inverse_failure_preserves_hessian(self):
        orig_chol = torch.linalg.cholesky
        orig_inv = torch.cholesky_inverse
        calls = {"inv": 0}
        captured = {}

        def fail_first_inv(mat, **kwargs):
            calls["inv"] += 1
            if calls["inv"] == 1:
                raise RuntimeError("simulated cholesky_inverse failure")
            return orig_inv(mat, **kwargs)

        def capture_upper(mat, *, upper=False, **kwargs):
            res = orig_chol(mat, upper=upper, **kwargs)
            if upper:
                captured["h_inv"] = res.clone()
            return res

        with patch.object(torch, "cholesky_inverse", side_effect=fail_first_inv):
            with patch.object(torch.linalg, "cholesky", side_effect=capture_upper):
                q = qm.gptq_lut_quantize(
                    self.w, self.h, nbits=4, group_size=self.group_size, dev="cpu"
                )

        self.assertEqual(calls["inv"], 2)
        self.assertTrue(torch.isfinite(q).all())
        reconstructed_inv = captured["h_inv"].T @ captured["h_inv"]
        err = (reconstructed_inv - self._expected_damped_inv(11.0)).abs().max().item()
        self.assertLess(err, 1e-5)

    def test_escalates_to_100x_damping(self):
        orig_chol = torch.linalg.cholesky
        calls = {"upper": 0}
        captured = {}

        def fail_two_upper(mat, *, upper=False, **kwargs):
            if upper:
                calls["upper"] += 1
                if calls["upper"] <= 2:
                    raise RuntimeError("simulated severe ill-conditioning")
            res = orig_chol(mat, upper=upper, **kwargs)
            if upper:
                captured["h_inv"] = res.clone()
            return res

        with patch.object(torch.linalg, "cholesky", side_effect=fail_two_upper):
            q = qm.gptq_lut_quantize(
                self.w, self.h, nbits=4, group_size=self.group_size, dev="cpu"
            )

        self.assertEqual(calls["upper"], 3)
        self.assertTrue(torch.isfinite(q).all())
        reconstructed_inv = captured["h_inv"].T @ captured["h_inv"]
        err = (reconstructed_inv - self._expected_damped_inv(101.0)).abs().max().item()
        self.assertLess(err, 1e-5)

    def test_reraises_when_all_damping_retries_fail(self):
        orig_chol = torch.linalg.cholesky

        def fail_all_upper(mat, *, upper=False, **kwargs):
            if upper:
                raise RuntimeError("persistent non-SPD inverse")
            return orig_chol(mat, upper=upper, **kwargs)

        with patch.object(torch.linalg, "cholesky", side_effect=fail_all_upper):
            with self.assertRaises(RuntimeError):
                qm.gptq_lut_quantize(
                    self.w, self.h, nbits=4, group_size=self.group_size, dev="cpu"
                )

    def test_non_pd_hessian_recovers(self):
        h_nonpd = self.h.clone()
        h_nonpd[0, 0] -= 5.0 * self.damp
        q = qm.gptq_lut_quantize(
            self.w, h_nonpd, nbits=4, group_size=self.group_size, dev="cpu"
        )
        self.assertEqual(q.dtype, torch.float16)
        self.assertTrue(torch.isfinite(q).all())


if __name__ == "__main__":
    unittest.main()
