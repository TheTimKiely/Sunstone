"""Record COPY streams and merge statements without emulating PostgreSQL."""

import re
from unittest.mock import MagicMock, Mock


class RecordingConnection(Mock):
    def _get_child_mock(self, **kwargs):
        return Mock(**kwargs)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.copies = []
        self.cursor = MagicMock()
        cursor = self.cursor.return_value.__enter__.return_value

        def copy(sql):
            match = re.fullmatch(r"COPY (pg_temp\.\w+) \(([^)]+)\) FROM STDIN", sql)
            assert match, sql
            record = {"stage": match[1], "columns": match[2].split(", "), "rows": []}
            self.copies.append(record)
            manager = MagicMock()
            manager.__enter__.return_value.write_row.side_effect = record["rows"].append
            return manager

        cursor.copy.side_effect = copy


def mapped_inserts(conn, table):
    """Expose actual mapped COPY values plus their one target merge statement."""
    result = []
    for call in conn.execute.call_args_list:
        statement = call.args[0]
        if f"INSERT INTO sunstone.{table} (" not in statement:
            continue
        if len(call.args) > 1:
            result.append((statement, call.args[1]))
            continue
        for copied in conn.copies:
            if f"FROM {copied['stage']} " in statement:
                for row in copied["rows"]:
                    values = dict(zip(copied["columns"], row, strict=True))
                    values.pop("_source_row_number")
                    result.append((statement, values))
    return result
