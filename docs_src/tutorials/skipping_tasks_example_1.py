from pathlib import Path
from typing import Annotated

from pytask import Product
from pytask import mark


@mark.skip(reason="Takes too long during development.")
def task_long_running(
    path: Annotated[Path, Product] = Path("time_intensive_product.pkl"),
) -> None: ...
