from pathlib import Path
from typing import Annotated

from pytask import Product
from pytask import mark


@mark.persist
def task_make_input_bold(
    input_path: Path = Path("input.md"),
    output_path: Annotated[Path, Product] = Path("output.md"),
) -> None:
    output_path.write_text("**" + input_path.read_text() + "**")
