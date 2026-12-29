"""Three independent tasks with enough work to show concurrent execution."""

from time import sleep


def task_prepare_data() -> None:
    sleep(1.2)


def task_fit_model() -> None:
    sleep(1.6)


def task_build_report() -> None:
    sleep(0.8)
