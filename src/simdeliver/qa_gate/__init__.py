"""
模块名称：src/simdeliver/qa_gate/__init__.py

功能概述：
    - Step 4b 三重交付准入门禁子包，提供 Gate A（几何/兼容/碰撞）、Gate B（MuJoCo 冒烟）与 Gate C（文档反查）

对外接口清单 (Public Interfaces)：
    - Func `load_qa_config`
    - Func `evaluate_gate_a`
    - Func `run_gate_b_mujoco_smoke`
    - Func `verify_gate_c_doc_parity`

独立运行方式 (Standalone Execution)：
    纯库子包，通过 import 调用。
"""

from __future__ import annotations

from simdeliver.qa_gate.gates import (
    evaluate_gate_a,
    load_qa_config,
    run_gate_b_mujoco_smoke,
    verify_gate_c_doc_parity,
)

__all__ = [
    "load_qa_config",
    "evaluate_gate_a",
    "run_gate_b_mujoco_smoke",
    "verify_gate_c_doc_parity",
]
