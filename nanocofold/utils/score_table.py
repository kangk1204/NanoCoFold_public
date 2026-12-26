"""Validate each subprocess response before replacing a previously published table."""
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

from . import shell
from .atomic import check_output
from .candidate_tables import check_keys, read_candidates


def run_score_table(env, argv, output: Path, inputs, key, required, **kwargs):
    check_keys(inputs, key)
    check_output(output)
    with TemporaryDirectory(dir=output.parent, prefix=".score-") as staging:
        staged = Path(staging) / output.name
        command = list(argv)
        command[command.index("--output") + 1] = str(staged)
        shell.run_in_env(env, command, **kwargs)
        if not staged.is_file() or staged.is_symlink():
            raise shell.ToolError(f"ESM 스코어링 출력이 없습니다: {output.name}")
        scores = read_candidates(staged)
        check_keys(scores, key)
        if set(scores[key]) != set(inputs[key]):
            raise ValueError("ESM 결과와 입력 후보의 ID가 일치하지 않습니다.")
        aligned = scores.set_index(key).loc[inputs[key]]
        for column in inputs.columns:
            if column == key:
                continue
            # Older variant tools emit only the ID and score.
            if column not in scores and key == "variant_id":
                continue
            if column not in scores or aligned[column].tolist() != inputs[column].tolist():
                raise ValueError(f"ESM 결과와 입력 후보의 {column} 값이 일치하지 않습니다.")
        for column in required:
            if (column not in scores or not pd.api.types.is_numeric_dtype(scores[column])
                    or pd.api.types.is_bool_dtype(scores[column])
                    or not np.isfinite(scores[column].to_numpy(dtype=float)).all()):
                raise ValueError(f"ESM 결과에 유효하지 않은 {column} 값이 있습니다.")
        check_output(output)
        staged.replace(output)
    return scores
