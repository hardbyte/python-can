from io import StringIO

from can import CSVReader


def test_empty_csv_closes_like_header_only():
    for contents in ("", "timestamp,arbitration_id,extended,remote,error,dlc,data\n"):
        stream = StringIO(contents)
        assert list(CSVReader(stream)) == []
        assert stream.closed
