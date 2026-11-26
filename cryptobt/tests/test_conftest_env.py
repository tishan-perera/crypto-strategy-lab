import os


def test_loky_cpu_count_set_for_sandbox():
    assert os.environ.get("LOKY_MAX_CPU_COUNT")
