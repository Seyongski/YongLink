"""Phase B static ownership and safety checks; real WPF fixture is separate."""
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
VIEW = (ROOT / 'desktop/T022ProjectView.cs').read_text(encoding='utf-8')
POLICY = (ROOT / 'desktop/T022ProjectPolicy.cs').read_text(encoding='utf-8')

class ProjectContract(unittest.TestCase):
    def test_factory_and_routes(self):
        self.assertIn('BuildT022ProjectView(Func<string,JsonElement,CancellationToken,Task<JsonElement>> call,Action<string,string?> navigate)', VIEW)
        for route in ('project-list', 'project-settings', 'project-graph', 'project-git'):
            self.assertIn('"' + route + '"', VIEW)

    def test_read_and_mutation_separated(self):
        for action in ('project.list', 'project.get', 'agents.list', 'budget.simulate', 'project.save_draft', 'plan.request'):
            self.assertIn('"' + action + '"', VIEW)
        self.assertNotIn('"queue.enqueue"', VIEW)
        self.assertNotIn('"plan.approve_start"', VIEW)  # U02 graph owns explicit approval.
        self.assertIn('expected_revision=revision', POLICY)
        self.assertIn('request_id=mutation?Guid.NewGuid()', POLICY)
        self.assertIn('projectRevision==revision', VIEW)
        self.assertIn('blockedUnknown', VIEW)
        self.assertIn('call("project.save_draft",pendingSave,ct)', VIEW)
        self.assertIn('planUncertain', VIEW)

    def test_fails_closed_and_no_local_persistence(self):
        self.assertIn('quota_state")=="fresh"', POLICY)
        self.assertIn('workspace_verified', POLICY)
        self.assertIn('mode_supported', POLICY)
        for forbidden in ('File.Write', 'Process.Start', 'CollaborationStore', 'AgentExecution', 'Bridge.Run'):
            self.assertNotIn(forbidden, VIEW + POLICY)
        self.assertIn('old?.Cancel()', VIEW)
        self.assertIn('old?.Dispose()', VIEW)

    def test_u05_compatibility(self):
        self.assertIn('dispatch_eligible', VIEW)
        self.assertIn('legacyReadOnly', VIEW)
        self.assertIn('Cap("graph.get")', VIEW)
        self.assertIn('tokens.Value<=100000000', POLICY)
        self.assertIn('JsonValueKind.Null', POLICY)

if __name__ == '__main__':
    unittest.main()
