"""Deterministic small-data GP/EI, independent of the UCB implementations."""
import math
import numpy as np


def ndtr(values):
    return np.asarray([0.5 * (1 + math.erf(float(v) / math.sqrt(2))) for v in values])


def kernel(a, b, length):
    return np.exp(-0.5 * np.sum(((a[:, None, :] - b[None, :, :]) / length) ** 2, axis=2))


class BayesOptimizer:
    def __init__(self, config):
        self.config = config
        self.x, self.y = [], []

    def suggest(self):
        c, n = self.config, len(self.y)
        rng = np.random.default_rng(c['seed'] + 100003 * n)
        lo, hi, d = c['weight_min'], c['weight_max'], len(c['parameters'])
        pool = rng.integers(lo, hi + 1, size=(c['candidate_pool'], d))
        _, indices = np.unique(pool, axis=0, return_index=True)
        pool = pool[np.sort(indices)]
        if self.x:
            pool = np.asarray([p for p in pool if p.tolist() not in self.x])
        if n == 0:
            return [50] * d, {'rule': 'midpoint_initial', 'observations': 0}
        if n < c['random_initial_candidates']:
            return pool[0].tolist(), {'rule': 'seeded_exploration', 'observations': n}
        x = (np.asarray(self.x, dtype=float) - lo) / (hi - lo)
        z = (pool.astype(float) - lo) / (hi - lo)
        y = np.asarray(self.y, dtype=float)
        scale = max(float(y.std()), 1e-9)
        target = (y - y.mean()) / scale
        best = None
        for length in c['kernel_length_scales']:
            for noise in c['noise_variances']:
                cov = kernel(x, x, length) + (noise + 1e-8) * np.eye(n)
                factor = np.linalg.cholesky(cov)
                alpha = np.linalg.solve(factor.T, np.linalg.solve(factor, target))
                likelihood = -0.5 * target @ alpha - np.log(np.diag(factor)).sum() - n / 2 * math.log(2 * math.pi)
                if best is None or likelihood > best[0]:
                    best = (likelihood, length, noise, factor, alpha)
        likelihood, length, noise, factor, alpha = best
        cross = kernel(x, z, length)
        mu = cross.T @ alpha
        sd = np.sqrt(np.maximum(1 - np.sum(np.linalg.solve(factor, cross)**2, axis=0), 1e-12))
        improvement = mu - target.max() - 0.01
        u = improvement / sd
        ei = improvement * ndtr(u) + sd * np.exp(-0.5 * u*u) / math.sqrt(2 * math.pi)
        index = int(ei.argmax())
        return pool[index].tolist(), dict(rule='gp_expected_improvement', observations=n,
            length_scale=length, noise_variance=noise, log_marginal_likelihood=float(likelihood),
            expected_improvement=float(ei[index]))

    def observe(self, weights, value):
        if len(weights) != len(self.config['parameters']) or not math.isfinite(value):
            raise ValueError('Invalid BO observation')
        if any(type(v) is not int or not self.config['weight_min'] <= v <= self.config['weight_max'] for v in weights):
            raise ValueError('BO weight outside registered domain')
        self.x.append(list(weights)); self.y.append(float(value))

    def best(self):
        if not self.y:
            raise ValueError('No completed training window')
        i = int(np.argmax(self.y))
        return self.x[i], self.y[i], i


def window_statistics(counts,clusters,names,initial_mask):
    """Stationary per-run hits using actual bin identities, not mixed-cluster uniformity."""
    if not counts:
        raise ValueError('Empty BO measurement window')
    matrix = np.asarray([[row[n] for n in names] for row in counts], dtype=float)
    if not np.isfinite(matrix).all() or (matrix < 0).any():
        raise ValueError('Invalid coverage counters')
    mask=np.asarray(initial_mask,dtype=bool)
    if mask.shape!=(len(names),):raise ValueError('Invalid frozen prior mask')
    probability=(matrix>0).mean(axis=0)
    views={g:float(probability[np.asarray(idx)[~mask[idx]]].sum()) for g,idx in clusters.items()}
    return float(probability[~mask].sum()/len(names)),views
