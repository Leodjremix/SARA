"""Safe AST-based formula parser and evaluator for custom indices."""
from __future__ import annotations

import ast
import operator
from typing import Any

import numpy as np
import pandas as pd

_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: lambda a, b: np.where(np.asarray(b, dtype=float) == 0, np.nan, np.asarray(a, dtype=float) / np.asarray(b, dtype=float)),
    ast.Pow: lambda a, b: np.power(np.asarray(a, dtype=float), np.asarray(b, dtype=float)),
}

_UNARY_OPS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}


def _safe_zscore(values: Any) -> np.ndarray:
    arr = np.asarray(values, dtype=float)
    mean = np.nanmean(arr)
    std = np.nanstd(arr)
    if not np.isfinite(std) or std == 0:
        return np.zeros_like(arr)
    return (arr - mean) / std


_SAFE_FUNCS = {
    "abs": np.abs,
    "sqrt": lambda x: np.sqrt(np.clip(np.asarray(x, dtype=float), 0, None)),
    "log": lambda x: np.log(np.where(np.asarray(x, dtype=float) > 0, np.asarray(x, dtype=float), np.nan)),
    "log1p": lambda x: np.log1p(np.where(np.asarray(x, dtype=float) > -1, np.asarray(x, dtype=float), np.nan)),
    "min": np.minimum,
    "max": np.maximum,
    "clip": np.clip,
    "zscore": _safe_zscore,
}


def validate_formula(expression: str, available_variables: list[str] | set[str] | None = None) -> dict:
    """Parse and validate a mathematical expression without executing arbitrary code."""
    expr = str(expression or "").strip()
    if not expr:
        raise ValueError("La formula non può essere vuota.")
    if len(expr) > 400:
        raise ValueError("La formula supera il limite massimo di 400 caratteri.")
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"Errore di sintassi nella formula: {exc.msg}") from None

    referenced: set[str] = set()

    def _walk(node: ast.AST) -> None:
        if isinstance(node, ast.Expression):
            _walk(node.body)
        elif isinstance(node, ast.BinOp):
            if type(node.op) not in _BIN_OPS:
                raise ValueError(f"Operatore non consentito: {type(node.op).__name__}")
            _walk(node.left)
            _walk(node.right)
        elif isinstance(node, ast.UnaryOp):
            if type(node.op) not in _UNARY_OPS:
                raise ValueError(f"Operatore unario non consentito: {type(node.op).__name__}")
            _walk(node.operand)
        elif isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in _SAFE_FUNCS:
                name = getattr(node.func, "id", type(node.func).__name__)
                raise ValueError(f"Funzione non consentita: '{name}'. Consentite: {', '.join(sorted(_SAFE_FUNCS))}.")
            if node.keywords:
                raise ValueError("Gli argomenti nominali non sono supportati nelle formule.")
            for arg in node.args:
                _walk(arg)
        elif isinstance(node, ast.Name):
            referenced.add(node.id)
        elif isinstance(node, ast.Constant):
            if not isinstance(node.value, (int, float)) or isinstance(node.value, bool):
                raise ValueError("Sono consentite solo costanti numeriche.")
        else:
            raise ValueError(f"Costrutto non consentito nella formula: {type(node).__name__}")

    _walk(tree)
    missing = []
    if available_variables is not None:
        avail = set(available_variables)
        missing = sorted(v for v in referenced if v not in avail)
    return {"valid": not missing, "variables": sorted(referenced), "missing_variables": missing}


def evaluate_formula(expression: str, frame: pd.DataFrame) -> pd.Series:
    """Evaluate a validated formula over numeric columns of a DataFrame."""
    info = validate_formula(expression, available_variables=list(frame.columns))
    if info["missing_variables"]:
        raise ValueError("Variabili mancanti nella formula: " + ", ".join(info["missing_variables"]))
    tree = ast.parse(expression.strip(), mode="eval")
    env = {col: pd.to_numeric(frame[col], errors="coerce").to_numpy(dtype=float) for col in info["variables"]}

    def _eval(node: ast.AST) -> Any:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant):
            return float(node.value)
        if isinstance(node, ast.Name):
            return env[node.id]
        if isinstance(node, ast.UnaryOp):
            return _UNARY_OPS[type(node.op)](_eval(node.operand))
        if isinstance(node, ast.BinOp):
            return _BIN_OPS[type(node.op)](_eval(node.left), _eval(node.right))
        if isinstance(node, ast.Call):
            args = [_eval(arg) for arg in node.args]
            return _SAFE_FUNCS[node.func.id](*args)
        raise ValueError(f"Nodo non supportato: {type(node).__name__}")

    raw = np.asarray(_eval(tree), dtype=float)
    if raw.ndim == 0:
        raw = np.full(len(frame), float(raw), dtype=float)
    return pd.Series(raw, index=frame.index, dtype=float)
