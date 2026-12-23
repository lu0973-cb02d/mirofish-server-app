"""Every Chinese text the server can show in the desktop app, as templates with numbered gaps.

The desktop app translates these on arrival when it runs in English, because many of them are
stored with a project and read again later. frontend/src/i18n/server-en.json holds the translations.
"""

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CJK = re.compile(r"[\u4e00-\u9fff]")
PATTERN = re.compile(r"\(\?|\[_|\w\|\w")
# Logs and command lines stay in Chinese.
SPOKEN = {"debug", "info", "warning", "error", "exception", "critical", "say", "print", "getpass", "add_argument", "compile"}
EVERYTHING = object()
# Texts written for the model, or code and names that never reach the page.
NOT_SHOWN = {
    "backend/app/services/ontology_generator.py": EVERYTHING,
    "backend/app/services/simulation_config_generator.py": EVERYTHING,
    "backend/app/services/zep_entity_reader.py": EVERYTHING,
    "backend/app/services/zep_tools.py": EVERYTHING,
    "backend/app/utils/locale.py": EVERYTHING,
    "backend/app/utils/ontology.py": EVERYTHING,
    "backend/scripts/recsys_model.py": EVERYTHING,
    "backend/scripts/validate_zep_cloud_integration.py": EVERYTHING,
    "backend/app/api/simulation.py": {""},
    "local_studio/remote_auth.py": {"main"},
    "local_studio/vertex_gateway.py": {"translate_request"},
}
# Of these files only a few functions talk to the user.
SHOWN = {
    "backend/app/services/oasis_profile_generator.py": {"generate_profiles_from_entities", "_outage_message"},
    "backend/app/services/report_agent.py": {"fail_interrupted"},
    "backend/app/services/zep_graph_memory_updater.py": {"notice", "_explain", "create_updater"},
}


def template(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        gaps = iter(range(len(node.values)))
        return "".join(part.value if isinstance(part, ast.Constant) else f"{{{next(gaps)}}}" for part in node.values)
    return ""


def called(node):
    function = node.func
    return function.attr if isinstance(function, ast.Attribute) else getattr(function, "id", "")


def texts():
    """{template: where it is used}"""
    found = {}
    for path in [*ROOT.glob("backend/app/**/*.py"), *ROOT.glob("backend/scripts/*.py"), *ROOT.glob("local_studio/**/*.py")]:
        name = path.relative_to(ROOT).as_posix()
        hidden, shown = NOT_SHOWN.get(name, set()), SHOWN.get(name)
        if hidden is EVERYTHING:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        parent = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        for node in ast.walk(tree):
            text = template(node)
            # Not shown: comments, texts that are only compared with, and patterns to search for.
            if not CJK.search(text) or PATTERN.search(text) or isinstance(
                    parent.get(node), (ast.JoinedStr, ast.Expr, ast.Compare)):
                continue
            function, spoken, up = "", False, node
            while up in parent:
                up = parent[up]
                spoken |= isinstance(up, ast.Call) and called(up) in SPOKEN
                if isinstance(up, (ast.FunctionDef, ast.AsyncFunctionDef)) and not function:
                    function = up.name
            if not spoken and function not in hidden and (shown is None or function in shown):
                found.setdefault(text, f"{name}:{node.lineno}")
    return found
