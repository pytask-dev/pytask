from pathlib import Path
from typing import Annotated

import pytask


@pytask.mark.persist
def task_make_input_bold(
    input_path: Path = Path("input.md"),
    output_path: Annotated[Path, pytask.Product] = Path("output.md"),
) -> None:
    output_path.write_text("**" + input_path.read_text() + "**")
