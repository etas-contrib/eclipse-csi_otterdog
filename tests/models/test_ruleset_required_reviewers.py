#  *******************************************************************************
#  Copyright (c) 2026 Eclipse Foundation and others.
#  This program and the accompanying materials are made available
#  under the terms of the Eclipse Public License 2.0
#  which is available at http://www.eclipse.org/legal/epl-v20.html
#  SPDX-License-Identifier: EPL-2.0
#  *******************************************************************************

import logging
from io import StringIO
from unittest.mock import patch

import pytest
from jsonbender import bend
from pretend import stub

from otterdog.models import FailureType, ValidationContext
from otterdog.models.github_organization import (
    GitHubOrganization,
    _associate_custom_repository_roles,
    _associate_required_reviewer_teams,
)
from otterdog.models.organization_ruleset import OrganizationRuleset
from otterdog.models.repo_ruleset import RepositoryRuleset
from otterdog.models.ruleset import PullRequestSettings, Ruleset
from otterdog.operations import Operation
from otterdog.providers.github.exception import GitHubException, InsufficientPermissionsException
from otterdog.providers.github.rest.org_client import OrgClient
from otterdog.utils import UNSET, Change, IndentingPrinter, LogLevel, patch_to_other

ORG_ID = "test-org"


def _pull_request_model_data(**overrides):
    data = {
        "required_approving_review_count": 1,
        "dismisses_stale_reviews": False,
        "requires_code_owner_review": False,
        "requires_last_push_approval": False,
        "requires_review_thread_resolution": False,
    }
    data.update(overrides)
    return data


def _reviewer(team="@test-org/integrators", file_patterns=None, minimum_approvals=1):
    return {
        "reviewer": team,
        "file_patterns": ["*"] if file_patterns is None else file_patterns,
        "minimum_approvals": minimum_approvals,
    }


def _team_provider(team_ids):
    calls = []

    async def get_team_ids(combined_slug):
        calls.append(combined_slug)
        return team_ids[combined_slug], "node-id"

    return stub(rest_api=stub(team=stub(get_team_ids=get_team_ids))), calls


def _validation_errors(settings):
    context = ValidationContext(stub(), stub(), [], set(), set(), None)
    settings.validate_required_reviewers(context, "ruleset[name='test']", ORG_ID)
    return [message for failure_type, message in context.validation_failures if failure_type == FailureType.ERROR]


class TestRequiredReviewersFromProvider:
    def test_team_is_mapped_to_its_slug(self):
        parameters = {
            "required_approving_review_count": 1,
            "required_reviewers": [
                {
                    "file_patterns": ["*", "!docs/**"],
                    "minimum_approvals": 2,
                    "reviewer": {"id": 42, "type": "Team", "team_slug": "test-org/integrators"},
                }
            ],
        }

        settings = PullRequestSettings.from_provider_data(ORG_ID, parameters)

        assert settings.required_reviewers == [_reviewer(file_patterns=["*", "!docs/**"], minimum_approvals=2)]

    def test_omitted_parameter_means_no_required_reviewers(self):
        settings = PullRequestSettings.from_provider_data(ORG_ID, {"required_approving_review_count": 1})

        assert settings.required_reviewers == []

    def test_team_without_known_slug_is_skipped_with_warning(self, caplog):
        parameters = {
            "required_reviewers": [
                {"file_patterns": ["*"], "minimum_approvals": 1, "reviewer": {"id": 42, "type": "Team"}}
            ]
        }

        with caplog.at_level(logging.WARNING, logger="otterdog.models.ruleset"):
            settings = PullRequestSettings.from_provider_data(ORG_ID, parameters)

        assert settings.required_reviewers == []
        assert "fail to map required reviewer '42', skipping" in caplog.text

    def test_slug_is_associated_to_the_team_id_when_loading_a_ruleset(self):
        github_ruleset = {
            "rules": [
                {"type": "deletion"},
                {
                    "type": "pull_request",
                    "parameters": {
                        "required_reviewers": [
                            {"file_patterns": ["*"], "minimum_approvals": 1, "reviewer": {"id": 42, "type": "Team"}},
                            {"file_patterns": ["*"], "minimum_approvals": 1, "reviewer": {"id": 43, "type": "Team"}},
                        ]
                    },
                },
            ]
        }

        _associate_required_reviewer_teams(github_ruleset, {"42": "test-org/integrators"})

        reviewers = github_ruleset["rules"][1]["parameters"]["required_reviewers"]
        assert reviewers[0]["reviewer"]["team_slug"] == "test-org/integrators"
        assert "team_slug" not in reviewers[1]["reviewer"]

    @pytest.mark.parametrize(
        "github_ruleset",
        [
            {},
            {"rules": None},
            {"rules": [{"type": "pull_request"}]},
            {"rules": [{"type": "pull_request", "parameters": None}]},
        ],
    )
    def test_ruleset_without_pull_request_parameters_is_left_untouched(self, github_ruleset):
        expected = dict(github_ruleset)

        _associate_required_reviewer_teams(github_ruleset, {"42": "test-org/integrators"})

        assert github_ruleset == expected

    def test_ruleset_is_loaded_with_its_required_reviewers(self):
        data = {
            "id": 1,
            "name": "Team review",
            "enforcement": "active",
            "target": "branch",
            "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
            "bypass_actors": [],
            "rules": [
                {
                    "type": "pull_request",
                    "parameters": {
                        "required_approving_review_count": 0,
                        "required_reviewers": [
                            {
                                "file_patterns": ["*"],
                                "minimum_approvals": 1,
                                "reviewer": {"id": 42, "type": "Team", "team_slug": "test-org/integrators"},
                            }
                        ],
                    },
                }
            ],
        }

        ruleset = RepositoryRuleset.from_provider_data(ORG_ID, data)

        assert ruleset.required_pull_request.required_reviewers == [_reviewer()]


class TestRequiredReviewersToProvider:
    async def test_team_slug_is_resolved_to_its_id(self):
        provider, calls = _team_provider({"test-org/integrators": 42})
        data = _pull_request_model_data(required_reviewers=[_reviewer(file_patterns=["src/**"], minimum_approvals=2)])

        result = await PullRequestSettings.dict_to_provider_data(ORG_ID, data, provider)

        assert calls == ["test-org/integrators"]
        assert result["required_reviewers"] == [
            {"file_patterns": ["src/**"], "minimum_approvals": 2, "reviewer": {"id": 42, "type": "Team"}}
        ]

    @pytest.mark.parametrize(
        "data",
        [
            _pull_request_model_data(),
            _pull_request_model_data(required_reviewers=UNSET),
            _pull_request_model_data(required_reviewers=[]),
        ],
    )
    async def test_parameter_is_only_sent_if_a_team_is_required(self, data):
        provider, _ = _team_provider({})

        result = await PullRequestSettings.dict_to_provider_data(ORG_ID, data, provider)

        assert "required_reviewers" not in result

    async def test_required_reviewers_are_part_of_the_pull_request_rule(self):
        provider, _ = _team_provider({"test-org/integrators": 42})
        data = {"required_pull_request": _pull_request_model_data(required_reviewers=[_reviewer()])}

        mapping = await Ruleset.get_mapping_to_provider(ORG_ID, data, provider)
        rules = bend(mapping, data)["rules"]

        assert rules[0]["type"] == "pull_request"
        assert rules[0]["parameters"]["required_reviewers"] == [
            {"file_patterns": ["*"], "minimum_approvals": 1, "reviewer": {"id": 42, "type": "Team"}}
        ]


class TestRequiredReviewersValidation:
    def test_valid_entries_are_accepted(self):
        settings = PullRequestSettings.from_model_data(
            _pull_request_model_data(required_reviewers=[_reviewer(), _reviewer("@test-org/docs", ["docs/**"], 0)])
        )

        assert _validation_errors(settings) == []

    def test_configuration_without_the_setting_stays_valid(self):
        settings = PullRequestSettings.from_model_data(_pull_request_model_data())

        assert settings.required_reviewers == []
        assert _validation_errors(settings) == []

    @pytest.mark.parametrize(
        "entry,expected",
        [
            ("@test-org/integrators", "expected an object"),
            (_reviewer(team="integrators"), "'reviewer' must be a team"),
            (_reviewer(team="@integrators"), "'reviewer' must be a team"),
            (_reviewer(team="@other-org/integrators"), "must be a team of organization 'test-org'"),
            (_reviewer(team="@test-org/Integrators"), "must use the lowercase slug"),
            (_reviewer(file_patterns=[]), "'file_patterns' must be a non-empty list"),
            (_reviewer(file_patterns="*"), "'file_patterns' must be a non-empty list"),
            (_reviewer(minimum_approvals=-1), "'minimum_approvals' must be a non-negative integer"),
            (_reviewer(minimum_approvals="1"), "'minimum_approvals' must be a non-negative integer"),
            ({**_reviewer(), "min_approvals": 1}, "unknown keys ['min_approvals']"),
        ],
    )
    def test_invalid_entry_is_rejected(self, entry, expected):
        settings = PullRequestSettings.from_model_data(_pull_request_model_data(required_reviewers=[entry]))

        errors = _validation_errors(settings)

        assert len(errors) == 1
        assert "required_pull_request.required_reviewers[0]" in errors[0]
        assert expected in errors[0]

    @pytest.mark.parametrize(
        "ruleset_type,parent",
        [
            (RepositoryRuleset, stub(name="test-repo", environments=[])),
            (OrganizationRuleset, GitHubOrganization("test-project", ORG_ID, stub())),
        ],
    )
    def test_failure_names_the_ruleset(self, ruleset_type, parent):
        ruleset = ruleset_type.from_model_data(
            {
                "name": "team-review",
                "target": "branch",
                "enforcement": "active",
                "bypass_actors": [],
                "include_refs": ["~DEFAULT_BRANCH"],
                "exclude_refs": [],
                "include_repo_names": ["~ALL"],
                "exclude_repo_names": [],
                "required_pull_request": _pull_request_model_data(required_reviewers=[_reviewer(team="integrators")]),
            }
        )
        root = stub(settings=stub(plan="enterprise"), repositories=[])
        context = ValidationContext(root, stub(), [], set(), set(), None)

        ruleset.validate(context, parent)

        errors = [message for failure_type, message in context.validation_failures if failure_type == FailureType.ERROR]
        assert any("team-review" in error and "'reviewer' must be a team" in error for error in errors), errors

    def test_more_than_the_supported_number_of_teams_is_rejected(self):
        reviewers = [_reviewer(f"@test-org/team-{index}") for index in range(16)]
        settings = PullRequestSettings.from_model_data(_pull_request_model_data(required_reviewers=reviewers))

        errors = _validation_errors(settings)

        assert len(errors) == 1
        assert "at most 15 are allowed" in errors[0]


class TestRequiredReviewersDifference:
    def _settings(self, reviewers):
        return PullRequestSettings.from_model_data(_pull_request_model_data(required_reviewers=reviewers))

    def test_same_reviewers_in_different_order_are_no_difference(self):
        expected = self._settings([_reviewer(file_patterns=["a", "b"]), _reviewer("@test-org/docs")])
        current = self._settings([_reviewer("@test-org/docs"), _reviewer(file_patterns=["a", "b"])])

        assert expected.get_difference_from(current) is None

    def test_changed_reviewers_are_a_difference(self):
        expected = self._settings([_reviewer(minimum_approvals=2)])
        current = self._settings([_reviewer(minimum_approvals=1)])

        change = expected.get_difference_from(current)

        assert change is not None
        assert change.to_value["required_reviewers"] == [_reviewer(minimum_approvals=2)]

    def test_added_reviewers_are_a_difference(self):
        assert self._settings([_reviewer()]).get_difference_from(self._settings([])) is not None

    def test_patch_only_contains_reviewers_missing_in_the_default(self):
        docs = _reviewer("@test-org/docs")

        assert patch_to_other([_reviewer(), docs], [docs]) == (True, [_reviewer()])
        assert patch_to_other([docs], [docs]) == (False, None)

    @pytest.mark.parametrize("other", [[], [_reviewer("@test-org/docs")]])
    def test_changed_order_of_file_patterns_is_a_difference(self, other):
        expected = self._settings([_reviewer(file_patterns=["*", "!docs/**"]), *other])
        current = self._settings([*other, _reviewer(file_patterns=["!docs/**", "*"])])

        assert expected.get_difference_from(current) is not None

    def test_patch_of_a_single_reviewer_to_an_empty_default(self):
        assert patch_to_other([_reviewer()], []) == (True, [_reviewer()])
        assert patch_to_other([_reviewer()], None) == (True, [_reviewer()])
        assert patch_to_other([], [_reviewer()]) == (False, [])

    @pytest.mark.parametrize(
        "current,expected,expected_lines",
        [
            ([], [_reviewer()], ["+ "]),
            ([_reviewer(minimum_approvals=1)], [_reviewer(minimum_approvals=2)], ["~ ", "->"]),
            ([_reviewer()], [], ["- "]),
        ],
    )
    @patch.multiple(Operation, __abstractmethods__=set())
    def test_changed_reviewers_are_printed_in_a_plan(self, current, expected, expected_lines):
        operation = Operation()  # type: ignore
        output = StringIO()
        operation.init(None, IndentingPrinter(output, log_level=LogLevel.ERROR))  # type: ignore

        operation.print_modified_dict(
            {"required_pull_request": Change({"required_reviewers": current}, {"required_reviewers": expected})}, ""
        )

        printed = output.getvalue()
        assert "@test-org/integrators" in printed
        for line in expected_lines:
            assert line in printed


class TestCustomRepositoryRoleBypassActor:
    def _ruleset_data(self, bypass_actors):
        return {
            "id": 1,
            "name": "test-ruleset",
            "enforcement": "active",
            "target": "branch",
            "conditions": {"ref_name": {"include": ["refs/heads/main"], "exclude": []}},
            "bypass_actors": bypass_actors,
            "rules": [],
        }

    def _role_provider(self, roles):
        calls = []

        async def get_custom_repository_roles(org_id):
            calls.append(org_id)
            return roles

        return stub(rest_api=stub(org=stub(get_custom_repository_roles=get_custom_repository_roles))), calls

    def test_custom_role_is_mapped_to_its_name(self):
        data = self._ruleset_data(
            [
                {"actor_type": "RepositoryRole", "actor_id": 5, "bypass_mode": "always"},
                {
                    "actor_type": "RepositoryRole",
                    "actor_id": 9001,
                    "role_name": "Release Manager",
                    "bypass_mode": "pull_request",
                },
            ]
        )

        result = bend(Ruleset.get_mapping_from_provider(ORG_ID, data), data)

        assert result["bypass_actors"] == ["#RepositoryAdmin", "#Release Manager:pull_request"]

    def test_role_without_known_name_is_skipped_with_warning(self, caplog):
        data = self._ruleset_data([{"actor_type": "RepositoryRole", "actor_id": 9001, "bypass_mode": "always"}])

        with caplog.at_level(logging.WARNING, logger="otterdog.models.ruleset"):
            result = bend(Ruleset.get_mapping_from_provider(ORG_ID, data), data)

        assert result["bypass_actors"] == []
        assert "fail to map repository role '9001', skipping" in caplog.text

    async def test_custom_role_name_is_resolved_to_its_id(self):
        provider, calls = self._role_provider([{"id": 9000, "name": "Other"}, {"id": 9001, "name": "Release Manager"}])
        data = {"bypass_actors": ["#Release Manager", "#Release Manager:pull_request"]}

        mapping = await Ruleset.get_mapping_to_provider(ORG_ID, data, provider)

        assert calls == [ORG_ID, ORG_ID]
        assert bend(mapping, data)["bypass_actors"] == [
            {"actor_id": 9001, "actor_type": "RepositoryRole", "bypass_mode": "always"},
            {"actor_id": 9001, "actor_type": "RepositoryRole", "bypass_mode": "pull_request"},
        ]

    async def test_custom_role_name_may_contain_a_colon(self):
        provider, _ = self._role_provider([{"id": 9001, "name": "Release: Manager"}])
        data = {"bypass_actors": ["#Release: Manager", "#Release: Manager:pull_request"]}

        mapping = await Ruleset.get_mapping_to_provider(ORG_ID, data, provider)

        assert bend(mapping, data)["bypass_actors"] == [
            {"actor_id": 9001, "actor_type": "RepositoryRole", "bypass_mode": "always"},
            {"actor_id": 9001, "actor_type": "RepositoryRole", "bypass_mode": "pull_request"},
        ]

    async def test_custom_role_named_like_a_predefined_role_is_not_mapped(self, caplog):
        provider, _ = self._role_provider([{"id": 9001, "name": "OrganizationAdmin"}])
        github_ruleset = {"bypass_actors": [{"actor_type": "RepositoryRole", "actor_id": 9001}]}

        with caplog.at_level(logging.WARNING):
            await _associate_custom_repository_roles(github_ruleset, ORG_ID, provider)

        assert "role_name" not in github_ruleset["bypass_actors"][0]
        assert "named like a predefined bypass actor" in caplog.text

    async def test_predefined_roles_are_resolved_without_a_lookup(self):
        provider, calls = self._role_provider([])
        data = {"bypass_actors": ["#RepositoryAdmin", "#OrganizationAdmin"]}

        mapping = await Ruleset.get_mapping_to_provider(ORG_ID, data, provider)

        assert calls == []
        assert bend(mapping, data)["bypass_actors"] == [
            {"actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "always"},
            {"actor_id": 1, "actor_type": "OrganizationAdmin", "bypass_mode": "always"},
        ]

    async def test_unknown_role_fails(self):
        provider, _ = self._role_provider([{"id": 9000, "name": "Other"}])

        with pytest.raises(RuntimeError, match="failed to resolve bypass actor '#Release Manager'"):
            await Ruleset.get_mapping_to_provider(ORG_ID, {"bypass_actors": ["#Release Manager"]}, provider)

    async def test_role_name_is_associated_to_the_role_id_when_loading_a_ruleset(self):
        provider, calls = self._role_provider([{"id": 9001, "name": "Release Manager"}])
        github_ruleset = {
            "bypass_actors": [
                {"actor_type": "RepositoryRole", "actor_id": 5},
                {"actor_type": "RepositoryRole", "actor_id": 9001},
                {"actor_type": "RepositoryRole", "actor_id": 9002},
                {"actor_type": "Team", "actor_id": 9001},
            ]
        }

        await _associate_custom_repository_roles(github_ruleset, ORG_ID, provider)

        assert calls == [ORG_ID]
        assert [actor.get("role_name") for actor in github_ruleset["bypass_actors"]] == [
            None,
            "Release Manager",
            None,
            None,
        ]

    @pytest.mark.parametrize(
        "github_ruleset",
        [{}, {"bypass_actors": None}, {"bypass_actors": [{"actor_type": "RepositoryRole", "actor_id": 5}]}],
    )
    async def test_custom_roles_are_not_retrieved_if_no_ruleset_refers_to_one(self, github_ruleset):
        provider, calls = self._role_provider([])

        await _associate_custom_repository_roles(github_ruleset, ORG_ID, provider)

        assert calls == []


class TestGetCustomRepositoryRoles:
    def _client(self, responses):
        calls = []

        async def request_json(method, url):
            calls.append((method, url))
            response = responses[len(calls) - 1]
            if isinstance(response, Exception):
                raise response
            return response

        return OrgClient(stub(requester=stub(request_json=request_json))), calls

    async def test_roles_are_retrieved_once_per_organization(self):
        roles = [{"id": 9001, "name": "Release Manager"}]
        client, calls = self._client([{"total_count": 1, "custom_roles": roles}])

        assert await client.get_custom_repository_roles(ORG_ID) == roles
        assert await client.get_custom_repository_roles(ORG_ID) == roles
        assert calls == [("GET", f"/orgs/{ORG_ID}/custom-repository-roles")]

    async def test_organization_without_custom_roles_support_has_none(self):
        client, _ = self._client([GitHubException("url", 404, "Not Found")])

        assert await client.get_custom_repository_roles(ORG_ID) == []

    @pytest.mark.parametrize(
        "failure",
        [
            GitHubException("url", 403, "Forbidden"),
            InsufficientPermissionsException("url", 403, "Forbidden", ["admin:org"]),
        ],
    )
    async def test_missing_permission_is_reported_and_means_no_known_roles(self, caplog, failure):
        client, _ = self._client([failure])

        with caplog.at_level(logging.WARNING):
            assert await client.get_custom_repository_roles(ORG_ID) == []

        assert "not permitted to read the custom repository roles" in caplog.text

    async def test_other_failures_are_raised_and_not_remembered(self):
        roles = [{"id": 9001, "name": "Release Manager"}]
        client, _ = self._client([GitHubException("url", 502, "Bad Gateway"), {"custom_roles": roles}])

        with pytest.raises(RuntimeError, match="failed retrieving custom repository roles"):
            await client.get_custom_repository_roles(ORG_ID)

        assert await client.get_custom_repository_roles(ORG_ID) == roles
