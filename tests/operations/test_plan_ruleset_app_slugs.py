#  *******************************************************************************
#  Copyright (c) 2026 Eclipse Foundation and others.
#  This program and the accompanying materials are made available
#  under the terms of the Eclipse Public License 2.0
#  which is available at http://www.eclipse.org/legal/epl-v20.html
#  SPDX-License-Identifier: EPL-2.0
#  *******************************************************************************

from io import StringIO
from unittest.mock import AsyncMock, patch

from pretend import stub

from otterdog.models import LivePatch
from otterdog.models.github_organization import GitHubOrganization
from otterdog.models.repo_ruleset import RepositoryRuleset
from otterdog.operations.plan import PlanOperation
from otterdog.operations.validate import ValidationStatus
from otterdog.utils import IndentingPrinter, LogLevel


async def test_live_plan_normalizes_new_ruleset_before_add(tmp_path):
    config_file = tmp_path / "org.jsonnet"
    config_file.write_text("{}")
    config = stub(
        name="test",
        github_id="test-org",
        jsonnet_config=stub(
            org_config_file=str(config_file), template_dir=str(tmp_path), init_template=AsyncMock()
        ),
    )
    ruleset = RepositoryRuleset.from_model_data(
        {
            "name": "main",
            "required_status_checks": {
                "strict": True,
                "do_not_enforce_on_create": False,
                "status_checks": ["15368:image-scan", "15368:sonar-scan", "15368:test-project"],
            },
        }
    )
    desired = GitHubOrganization("test", "test-org", None)
    desired.repositories = [stub(rulesets=[ruleset])]
    current = GitHubOrganization("test", "test-org", None)
    lookup = AsyncMock(return_value="github-actions")
    operation = PlanOperation(True, "", False, False, False, "")
    operation._gh_client = stub(rest_api=stub(app=stub(get_app_slug=lookup)))
    output = StringIO()
    operation.init(None, IndentingPrinter(output, log_level=LogLevel.ERROR))

    def generate_add(current_org, context, handler):
        assert current_org is current
        handler(LivePatch.of_addition(ruleset, None, RepositoryRuleset.apply_live_patch))

    with (
        patch.object(operation, "load_expected_org", return_value=desired),
        patch.object(operation, "load_current_org", new=AsyncMock(return_value=current)),
        patch.object(operation, "validate", new=AsyncMock(return_value=ValidationStatus())),
        patch.object(desired, "generate_live_patch", side_effect=generate_add),
    ):
        assert await operation._generate_diff_internal(config) == 0

    assert "github-actions:image-scan" in output.getvalue()
    assert "github-actions:sonar-scan" in output.getvalue()
    assert "github-actions:test-project" in output.getvalue()
    assert "15368:" not in output.getvalue()
