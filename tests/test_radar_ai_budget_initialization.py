import ast
import unittest
from pathlib import Path


class RadarAIBudgetInitializationTests(unittest.TestCase):
    def test_cycle_initializes_ai_counters_before_first_read(self):
        source_path = Path(__file__).resolve().parents[1] / "app" / "jobs.py"
        source = source_path.read_text(encoding="utf-8")
        module = ast.parse(source)

        cycle = next(
            node for node in module.body
            if isinstance(node, ast.AsyncFunctionDef)
            and node.name == "stock_radar_cycle"
        )

        assignments = {}
        first_reads = {}
        for node in ast.walk(cycle):
            if not isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                continue
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name) and target.id in {"ai_used", "ai_budget"}:
                    assignments[target.id] = min(assignments.get(target.id, node.lineno), node.lineno)

        for node in ast.walk(cycle):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                if node.id in {"ai_used", "ai_budget"}:
                    first_reads[node.id] = min(
                        first_reads.get(node.id, node.lineno), node.lineno
                    )

        for name in ("ai_used", "ai_budget"):
            self.assertIn(name, assignments, f"{name} must be initialized")
            self.assertIn(name, first_reads, f"{name} must be used by the cycle")
            self.assertLess(
                assignments[name],
                first_reads[name],
                f"{name} is read before initialization",
            )

    def test_ai_budget_uses_configured_per_cycle_limit(self):
        source_path = Path(__file__).resolve().parents[1] / "app" / "jobs.py"
        source = source_path.read_text(encoding="utf-8")
        self.assertIn(
            "ai_budget = max(0, int(settings.ai_max_calls_per_cycle))",
            source,
        )


if __name__ == "__main__":
    unittest.main()
