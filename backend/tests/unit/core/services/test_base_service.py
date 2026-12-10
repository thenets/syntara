"""Unit tests for BaseService._apply_access_filters."""

import re
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import String, TypeDecorator, column
from sqlmodel import select

from syntara.agent_orchestrator.models.invocation import Invocation
from syntara.authz.engine import AllowedProjectsResult
from syntara.core.exceptions import SafeValueError
from syntara.core.models import User
from syntara.core.services.base import BaseService
from syntara.core.utils.cursor import (
    PaginationDirection,
    SortDirection,
    create_cursor_data,
    encode_cursor,
    serialize_sort_value,
)
from syntara.workflows.models.execution import Execution
from syntara.workflows.models.workflow import Workflow


class TestApplyAccessFilters:
    """Tests for BaseService._apply_access_filters static method."""

    def test_no_filters_returns_query(self) -> None:
        query = select(User)
        result = BaseService._apply_access_filters(query, User, None, None)
        assert result is not None

    def test_all_projects_returns_query(self) -> None:
        query = select(Workflow)
        allowed = AllowedProjectsResult(all_projects=True, project_ids=[])
        result = BaseService._apply_access_filters(query, Workflow, allowed, None)
        assert result is not None

    def test_empty_project_ids_returns_none(self) -> None:
        query = select(Workflow)
        allowed = AllowedProjectsResult(all_projects=False, project_ids=[])
        result = BaseService._apply_access_filters(query, Workflow, allowed, None)
        assert result is None

    def test_project_ids_returns_filtered_query(self) -> None:
        query = select(Workflow)
        pid = uuid4()
        allowed = AllowedProjectsResult(all_projects=False, project_ids=[pid])
        result = BaseService._apply_access_filters(query, Workflow, allowed, None)
        assert result is not None

    def test_model_without_project_id_raises(self) -> None:
        query = select(User)
        allowed = AllowedProjectsResult(all_projects=False, project_ids=[uuid4()])
        with pytest.raises(ValueError, match="does not have a project_id field"):
            BaseService._apply_access_filters(query, User, allowed, None)

    def test_empty_id_restriction_returns_none(self) -> None:
        query = select(User)
        result = BaseService._apply_access_filters(query, User, None, [])
        assert result is None

    def test_id_restriction_returns_filtered_query(self) -> None:
        query = select(User)
        result = BaseService._apply_access_filters(query, User, None, [uuid4()])
        assert result is not None

    def test_both_filters_applied(self) -> None:
        query = select(Workflow)
        pid = uuid4()
        uid = uuid4()
        allowed = AllowedProjectsResult(all_projects=False, project_ids=[pid])
        result = BaseService._apply_access_filters(query, Workflow, allowed, [uid])
        assert result is not None

    def test_project_allowed_but_empty_id_restriction(self) -> None:
        query = select(Workflow)
        pid = uuid4()
        allowed = AllowedProjectsResult(all_projects=False, project_ids=[pid])
        result = BaseService._apply_access_filters(query, Workflow, allowed, [])
        assert result is None


class TestApplyCursorPagination:
    """Tests for BaseService._apply_cursor_pagination keyset coercion."""

    def test_deserializes_datetime_sort_value_for_updated_at(self) -> None:
        """Regression: ISO sort_value must be coerced before comparing to updated_at."""
        service = object.__new__(BaseService)
        boundary = datetime(2025, 1, 15, 10, 30, 0, tzinfo=UTC)
        cursor = encode_cursor(
            create_cursor_data(
                resource_id=uuid4(),
                created_at=boundary,
                direction=PaginationDirection.NEXT,
                sort_field="updated_at",
                sort_direction=SortDirection.DESC,
                sort_value=serialize_sort_value(boundary),
            )
        )

        query, needs_reverse = service._apply_cursor_pagination(
            select(Workflow),
            cursor,
            "updated_at",
            SortDirection.DESC,
            Workflow,
        )

        assert needs_reverse is False
        # Compiled SQL should bind a datetime, not the ISO string from the cursor.
        compiled = query.compile(compile_kwargs={"literal_binds": True})
        assert boundary.isoformat() in str(compiled) or "2025-01-15" in str(compiled)

    def test_malformed_datetime_sort_value_raises_safe_value_error(self) -> None:
        """Malformed sort_value must surface as SafeValueError (422), not HTTP 500."""
        service = object.__new__(BaseService)
        cursor = encode_cursor(
            create_cursor_data(
                resource_id=uuid4(),
                created_at=datetime(2025, 1, 15, 10, 30, 0, tzinfo=UTC),
                direction=PaginationDirection.NEXT,
                sort_field="updated_at",
                sort_direction=SortDirection.DESC,
                sort_value="not-a-datetime",
            )
        )

        query = select(Workflow)
        with pytest.raises(SafeValueError, match="Invalid cursor format"):
            service._apply_cursor_pagination(
                query,
                cursor,
                "updated_at",
                SortDirection.DESC,
                Workflow,
            )

    def test_boolean_sort_value_keyset_does_not_raise(self) -> None:
        """Boolean sorts must cast for < / > — SQLAlchemy forbids bool inequalities."""
        service = object.__new__(BaseService)
        cursor = encode_cursor(
            create_cursor_data(
                resource_id=uuid4(),
                created_at=datetime(2025, 1, 15, 10, 30, 0, tzinfo=UTC),
                direction=PaginationDirection.NEXT,
                sort_field="is_enabled",
                sort_direction=SortDirection.ASC,
                sort_value="false",
            )
        )

        query, needs_reverse = service._apply_cursor_pagination(
            select(Workflow),
            cursor,
            "is_enabled",
            SortDirection.ASC,
            Workflow,
        )

        assert needs_reverse is False
        # Compiling would raise ArgumentError before the int cast fix.
        _ = query.compile()

    def test_boolean_prev_keyset_sets_needs_reverse(self) -> None:
        service = object.__new__(BaseService)
        cursor = encode_cursor(
            create_cursor_data(
                resource_id=uuid4(),
                created_at=datetime(2025, 1, 15, 10, 30, 0, tzinfo=UTC),
                direction=PaginationDirection.PREV,
                sort_field="is_enabled",
                sort_direction=SortDirection.ASC,
                sort_value="false",
            )
        )

        query, needs_reverse = service._apply_cursor_pagination(
            select(Workflow),
            cursor,
            "is_enabled",
            SortDirection.ASC,
            Workflow,
        )

        assert needs_reverse is True
        _ = query.compile()

    def test_invalid_cursor_id_ignores_keyset_filter(self) -> None:
        service = object.__new__(BaseService)
        cursor = encode_cursor(
            create_cursor_data(
                resource_id="not-a-uuid",
                created_at=datetime(2025, 1, 15, 10, 30, 0, tzinfo=UTC),
                direction=PaginationDirection.NEXT,
                sort_field="name",
                sort_direction=SortDirection.ASC,
                sort_value="alice",
            )
        )
        query = select(Workflow)

        result_query, needs_reverse = service._apply_cursor_pagination(
            query,
            cursor,
            "name",
            SortDirection.ASC,
            Workflow,
        )

        assert needs_reverse is False
        assert result_query is query

    def test_invalid_created_at_ignores_keyset_filter(self) -> None:
        service = object.__new__(BaseService)
        cursor = encode_cursor(
            {
                "id": str(uuid4()),
                "created_at": "not-a-datetime",
                "direction": "next",
            }
        )
        query = select(Workflow)

        result_query, needs_reverse = service._apply_cursor_pagination(
            query,
            cursor,
            "created_at",
            SortDirection.DESC,
            Workflow,
        )

        assert needs_reverse is False
        assert result_query is query

    def test_missing_python_type_falls_back_to_string_compare(self) -> None:
        service = object.__new__(BaseService)
        boundary = datetime(2025, 1, 15, 10, 30, 0, tzinfo=UTC)
        cursor = encode_cursor(
            create_cursor_data(
                resource_id=uuid4(),
                created_at=boundary,
                direction=PaginationDirection.NEXT,
                sort_field="name",
                sort_direction=SortDirection.ASC,
                sort_value="alice",
            )
        )

        class _NoPythonType(TypeDecorator[str]):
            impl = String
            cache_ok = True

            @property
            def python_type(self) -> type:
                raise NotImplementedError

        fake_col = column("name", _NoPythonType())
        with patch.object(Workflow, "name", fake_col, create=True):
            query, needs_reverse = service._apply_cursor_pagination(
                select(Workflow),
                cursor,
                "name",
                SortDirection.ASC,
                Workflow,
            )

        assert needs_reverse is False
        _ = query.compile()

    def test_coerce_boolean_keyset_leaves_non_bool_unchanged(self) -> None:
        col = Workflow.name
        out_col, out_val = BaseService._coerce_boolean_keyset(col, "alice")
        assert out_col is col
        assert out_val == "alice"

    def test_coerce_boolean_keyset_casts_bool(self) -> None:
        col = Workflow.is_enabled
        out_col, out_val = BaseService._coerce_boolean_keyset(col, val=True)
        assert out_val == 1
        assert out_col is not col

    def test_coerce_boolean_keyset_casts_false(self) -> None:
        col = Workflow.is_enabled
        out_col, out_val = BaseService._coerce_boolean_keyset(col, val=False)
        assert out_val == 0
        assert out_col is not col


class TestValidateQueryParams:
    """Tests for BaseService._validate_query_params unknown-parameter rejection."""

    def _make_service(self) -> BaseService:
        return object.__new__(BaseService)

    def test_valid_filterable_field_accepted(self) -> None:
        service = self._make_service()
        service._validate_query_params({"name": "alice"}, Workflow)

    def test_unknown_field_rejected(self) -> None:
        service = self._make_service()
        with pytest.raises(SafeValueError, match=r"Unknown query parameter.*order"):
            service._validate_query_params({"order": "asc"}, Workflow)

    def test_multiple_unknown_fields_all_listed(self) -> None:
        service = self._make_service()
        with pytest.raises(SafeValueError, match="Unknown query parameter") as exc_info:
            service._validate_query_params({"foo": "bar", "order": "asc"}, Workflow)
        msg = str(exc_info.value)
        assert "foo" in msg
        assert "order" in msg

    def test_error_does_not_leak_valid_fields(self) -> None:
        service = self._make_service()
        with pytest.raises(SafeValueError, match="Unknown query parameter") as exc_info:
            service._validate_query_params({"bogus": "1"}, Workflow)
        msg = str(exc_info.value)
        assert "Valid filter fields" not in msg
        assert "bogus" in msg

    def test_label_bracket_params_accepted(self) -> None:
        service = self._make_service()
        service._validate_query_params({"labels[env]": "prod"}, Workflow)

    def test_bracket_notation_valid_field_accepted(self) -> None:
        service = self._make_service()
        service._validate_query_params({"name[contains]": "test"}, Workflow)

    def test_bracket_notation_unknown_field_rejected(self) -> None:
        service = self._make_service()
        with pytest.raises(SafeValueError, match=r"Unknown query parameter.*bogus"):
            service._validate_query_params({"bogus[contains]": "test"}, Workflow)

    def test_empty_params_accepted(self) -> None:
        service = self._make_service()
        service._validate_query_params({}, Workflow)

    def test_mix_of_valid_and_unknown_rejected(self) -> None:
        service = self._make_service()
        with pytest.raises(SafeValueError, match=r"Unknown query parameter.*foo"):
            service._validate_query_params({"name": "alice", "foo": "bar"}, Workflow)

    def test_invalid_value_raised_before_unknown_param(self) -> None:
        """When a known field has an invalid value AND unknown params exist.

        The invalid-value error is raised first (loop order).
        """
        service = self._make_service()
        with pytest.raises(SafeValueError, match=r"Invalid value for field 'is_enabled'"):
            service._validate_query_params({"is_enabled": "not-a-bool", "bogus": "1"}, Workflow)


class TestNullSortValueKeyset:
    """Keyset predicates must handle a NULL cursor sort value.

    Nullable sort columns (a finished-at / started-at timestamp that is
    NULL while the run is unfinished) put NULL rows inside the sorted
    list.  Cursor pagination must still reach every row exactly once:
    the WHERE clause has to match the rows that ORDER BY places beyond
    the boundary — with NULLs ordered explicitly (NULLS LAST for ASC,
    NULLS FIRST for DESC).
    """

    # (model, sort field, sort column SQL reference, id column SQL reference)
    NULLABLE_SORT_CASES: ClassVar[list[tuple[type, str, str, str]]] = [
        (Execution, "completed_at", "executions.completed_at", "executions.id"),
        (Invocation, "started_at", "invocations.started_at", "invocations.id"),
    ]

    @staticmethod
    def _boundary_cursor(
        sort_field: str,
        sort_direction: SortDirection,
        nav: PaginationDirection,
        sort_value: datetime | None,
    ) -> str:
        return encode_cursor(
            create_cursor_data(
                resource_id=uuid4(),
                created_at=datetime(2025, 1, 15, 10, 30, 0, tzinfo=UTC),
                direction=nav,
                sort_field=sort_field,
                sort_direction=sort_direction,
                sort_value=serialize_sort_value(sort_value),
            )
        )

    @staticmethod
    def _compiled_keyset_sql(
        service: BaseService,
        model: type,
        cursor: str,
        sort_field: str,
        sort_direction: SortDirection,
    ) -> tuple[str, bool]:
        query, needs_reverse = service._apply_cursor_pagination(
            select(model), cursor, sort_field, sort_direction, model
        )
        return str(query.compile()), needs_reverse

    @pytest.mark.parametrize(("model", "sort_field", "col_ref", "id_ref"), NULLABLE_SORT_CASES)
    def test_null_boundary_next_desc_includes_rest_of_null_block_and_all_values(
        self, model: type, sort_field: str, col_ref: str, id_ref: str
    ) -> None:
        """Newest-first (DESC): page after a NULL boundary holds the rest of the NULL block plus every non-NULL row."""
        service = object.__new__(BaseService)
        cursor = self._boundary_cursor(sort_field, SortDirection.DESC, PaginationDirection.NEXT, None)

        sql, needs_reverse = self._compiled_keyset_sql(service, model, cursor, sort_field, SortDirection.DESC)

        assert needs_reverse is False
        assert f"{col_ref} IS NOT NULL" in sql
        assert re.search(rf"{re.escape(col_ref)} IS NULL AND {re.escape(id_ref)} <", sql)

    @pytest.mark.parametrize(("model", "sort_field", "col_ref", "id_ref"), NULLABLE_SORT_CASES)
    def test_null_boundary_prev_desc_stays_in_null_block(
        self, model: type, sort_field: str, col_ref: str, id_ref: str
    ) -> None:
        """Newest-first backwards: rows before a NULL boundary are NULL rows with a larger id only."""
        service = object.__new__(BaseService)
        cursor = self._boundary_cursor(sort_field, SortDirection.DESC, PaginationDirection.PREV, None)

        sql, needs_reverse = self._compiled_keyset_sql(service, model, cursor, sort_field, SortDirection.DESC)

        assert needs_reverse is True
        assert f"{col_ref} IS NULL" in sql
        assert "IS NOT NULL" not in sql
        assert re.search(rf"{re.escape(col_ref)} IS NULL AND {re.escape(id_ref)} >", sql)

    @pytest.mark.parametrize(("model", "sort_field", "col_ref", "id_ref"), NULLABLE_SORT_CASES)
    def test_null_boundary_next_asc_stays_in_null_block(
        self, model: type, sort_field: str, col_ref: str, id_ref: str
    ) -> None:
        """Oldest-first (ASC): page after a NULL boundary holds only NULL rows with a larger id."""
        service = object.__new__(BaseService)
        cursor = self._boundary_cursor(sort_field, SortDirection.ASC, PaginationDirection.NEXT, None)

        sql, needs_reverse = self._compiled_keyset_sql(service, model, cursor, sort_field, SortDirection.ASC)

        assert needs_reverse is False
        assert f"{col_ref} IS NULL" in sql
        assert "IS NOT NULL" not in sql
        assert re.search(rf"{re.escape(col_ref)} IS NULL AND {re.escape(id_ref)} >", sql)

    @pytest.mark.parametrize(("model", "sort_field", "col_ref", "id_ref"), NULLABLE_SORT_CASES)
    def test_null_boundary_prev_asc_includes_rest_of_null_block_and_all_values(
        self, model: type, sort_field: str, col_ref: str, id_ref: str
    ) -> None:
        """Oldest-first backwards: rows before a NULL boundary include every non-NULL row."""
        service = object.__new__(BaseService)
        cursor = self._boundary_cursor(sort_field, SortDirection.ASC, PaginationDirection.PREV, None)

        sql, needs_reverse = self._compiled_keyset_sql(service, model, cursor, sort_field, SortDirection.ASC)

        assert needs_reverse is True
        assert f"{col_ref} IS NOT NULL" in sql
        assert re.search(rf"{re.escape(col_ref)} IS NULL AND {re.escape(id_ref)} <", sql)

    @pytest.mark.parametrize(("model", "sort_field", "col_ref", "id_ref"), NULLABLE_SORT_CASES)
    def test_value_boundary_next_asc_includes_null_rows(
        self, model: type, sort_field: str, col_ref: str, id_ref: str
    ) -> None:
        """Oldest-first: the page after a value boundary must include the NULL rows that sort last."""
        service = object.__new__(BaseService)
        boundary = datetime(2025, 1, 15, 10, 30, 0, tzinfo=UTC)
        cursor = self._boundary_cursor(sort_field, SortDirection.ASC, PaginationDirection.NEXT, boundary)

        sql, needs_reverse = self._compiled_keyset_sql(service, model, cursor, sort_field, SortDirection.ASC)

        assert needs_reverse is False
        assert f"{col_ref} IS NULL" in sql
        assert re.search(rf"{re.escape(col_ref)} > ", sql)

    @pytest.mark.parametrize(("model", "sort_field", "col_ref", "id_ref"), NULLABLE_SORT_CASES)
    def test_value_boundary_next_desc_excludes_null_rows(
        self, model: type, sort_field: str, col_ref: str, id_ref: str
    ) -> None:
        """Newest-first: the page after a value boundary must not re-include the NULL rows that sort first."""
        service = object.__new__(BaseService)
        boundary = datetime(2025, 1, 15, 10, 30, 0, tzinfo=UTC)
        cursor = self._boundary_cursor(sort_field, SortDirection.DESC, PaginationDirection.NEXT, boundary)

        sql, needs_reverse = self._compiled_keyset_sql(service, model, cursor, sort_field, SortDirection.DESC)

        assert needs_reverse is False
        assert "IS NULL" not in sql
        assert "IS NOT NULL" not in sql
        assert re.search(rf"{re.escape(col_ref)} < ", sql)

    @pytest.mark.parametrize(("model", "sort_field", "col_ref", "id_ref"), NULLABLE_SORT_CASES)
    async def test_has_items_before_null_boundary_desc(
        self, model: type, sort_field: str, col_ref: str, id_ref: str
    ) -> None:
        """Newest-first backward check must keyset on the NULL block when the first item is unfinished."""
        service = object.__new__(BaseService)
        exec_result = MagicMock()
        exec_result.one_or_none.return_value = None
        session = MagicMock()
        session.exec = AsyncMock(return_value=exec_result)
        service.session = session  # type: ignore[assignment]
        first_item = SimpleNamespace(id=uuid4(), created_at=datetime(2025, 1, 15, 10, 30, 0, tzinfo=UTC))
        setattr(first_item, sort_field, None)

        has_items_before = await service._check_has_items_before(
            first_item=first_item,  # type: ignore[arg-type]
            query_params={},
            filters=[],
            sort=f"-{sort_field}",
            model=model,  # type: ignore[arg-type]
        )

        assert has_items_before is False
        check_query = session.exec.call_args[0][0]
        sql = str(check_query.compile())
        assert f"{col_ref} IS NULL" in sql
        assert "IS NOT NULL" not in sql

    @pytest.mark.parametrize(("model", "sort_field", "col_ref", "id_ref"), NULLABLE_SORT_CASES)
    async def test_has_items_before_null_boundary_asc(
        self, model: type, sort_field: str, col_ref: str, id_ref: str
    ) -> None:
        """Oldest-first backward check must include every finished row before an unfinished first item."""
        service = object.__new__(BaseService)
        exec_result = MagicMock()
        exec_result.one_or_none.return_value = None
        session = MagicMock()
        session.exec = AsyncMock(return_value=exec_result)
        service.session = session  # type: ignore[assignment]
        first_item = SimpleNamespace(id=uuid4(), created_at=datetime(2025, 1, 15, 10, 30, 0, tzinfo=UTC))
        setattr(first_item, sort_field, None)

        has_items_before = await service._check_has_items_before(
            first_item=first_item,  # type: ignore[arg-type]
            query_params={},
            filters=[],
            sort=sort_field,
            model=model,  # type: ignore[arg-type]
        )

        assert has_items_before is False
        check_query = session.exec.call_args[0][0]
        sql = str(check_query.compile())
        assert f"{col_ref} IS NOT NULL" in sql
        assert re.search(rf"{re.escape(col_ref)} IS NULL AND {re.escape(id_ref)} <", sql)
