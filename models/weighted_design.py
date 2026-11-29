"""Weighted normal equations for designs with only a few entries per row."""

import numpy as np


def normal_equations(columns, weights, targets, width, *, rhs_weights=None):
    """Accumulate X.T W X and X.T W y from (column indices, values) pairs."""
    weights, targets = np.asarray(weights), np.asarray(targets)
    single_target = weights.ndim == 1
    if single_target:
        weights, targets = weights[:, None], targets[:, None]
    weighted_targets = targets * (weights if rhs_weights is None else np.asarray(rhs_weights).reshape(weights.shape))
    batches = weights.T
    gram = np.zeros((len(batches), width, width))
    rhs = np.zeros((len(batches), width))
    for i, (indices, values) in enumerate(columns):
        for k, target in enumerate(weighted_targets.T):
            rhs[k] += np.bincount(indices, values * target, minlength=width)
        for j in range(i, len(columns)):
            other_indices, other_values = columns[j]
            cells = indices * width + other_indices
            products = values * other_values
            for k, weight in enumerate(batches):
                block = np.bincount(cells, weight * products, minlength=width ** 2).reshape(width, width)
                gram[k] += block
                if i != j:
                    gram[k] += block.T
    return (gram[0], rhs[0]) if single_target else (gram, rhs)
