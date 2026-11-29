"""Make model-written prose safe for LaTeX without touching the LaTeX the model wrote on purpose.

Small models write identifiers and error messages as plain text ("the SST2_Subset dataset", "pos_label=1",
"95% of the data", "R&D"). In LaTeX a bare ``_`` outside math is an error ("Missing $ inserted") that breaks the whole
PDF, ``%`` silently comments out the rest of the line, and ``&`` / ``#`` are errors too. These characters are escaped
in the prose, but not inside math, command arguments that take identifiers (``\\cite{a_b}``, ``\\label``, ``\\ref``,
``\\url``, ``\\href``) or environments where they have a meaning (tables, aligned equations).
"""

from __future__ import annotations

import re

_PROTECTED = re.compile(
    r"\\begin\{(tabular\*?|tabularx|table\*?|align\*?|aligned|array|equation\*?|eqnarray\*?|gather\*?|multline\*?|"
    r"matrix|pmatrix|bmatrix|cases|verbatim|lstlisting|algorithmic|algorithm)\}.*?\\end\{\1\}"
    r"|\$\$.*?\$\$|(?<!\\)\$(?:[^$\\]|\\.)+?\$|\\\(.*?\\\)|\\\[.*?\\\]"
    r"|\\(?:cite[tp]?|citep|citet|ref|eqref|label|url|href|includegraphics|input|bibitem)\*?(?:\[[^\]]*\])?\{[^}]*\}",
    re.DOTALL)
_SPECIAL = re.compile(r"(?<!\\)([_%&#])")


def escape_prose(text: str) -> str:
    """``text`` with bare ``_ % & #`` escaped outside math, identifier arguments and tabular/math environments."""
    if not text:
        return text
    out, pos = [], 0
    for m in _PROTECTED.finditer(text):
        out.append(_SPECIAL.sub(r"\\\1", text[pos:m.start()]))
        out.append(m.group(0))
        pos = m.end()
    out.append(_SPECIAL.sub(r"\\\1", text[pos:]))
    return "".join(out)
