"""Importing this package registers every strategy in ``base.REGISTRY``."""
from cryptobt.strategies import baselines  # noqa: F401
from cryptobt.strategies import funding, hp_trend, knn, nn_quantile, pairs  # noqa: F401
