"""A second checker for plans, written apart from the planner (nothing here imports
app.planner), so the evaluation doesn't rest only on the app's own validator."""

from verifier.check import Report, verify

__all__ = ["Report", "verify"]
