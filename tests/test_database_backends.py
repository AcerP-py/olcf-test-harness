from oth.libraries.oth_database_loggers.db_backends.oth_influxdb import InfluxDBLogger
from oth.libraries.oth_database_loggers.oth_database_logger import OthDatabaseLogger


def test_multiple_influxdb(make_config):

    test_uri = "https://a.com:1234/api/v2/write?org=myorg&bucket=mybucket&precision=ns;https://b.com/api/v2/write?org=myorg&bucket=mybucket"
    test_token = "mytoken1234;mytoken5678"
    make_config({"OTHCTL_INFLUXDB_URI": test_uri, "OTHCTL_INFLUXDB_TOKEN": test_token})

    othdb_logger = OthDatabaseLogger(check_health=False)
    assert len(othdb_logger.enabled_backends) == 2


def test_influxdb_url_parsing():

    test_url = "https://a.com:1234/api/v2/write?org=myorg&bucket=mybucket&precision=myprecision"

    db_backend = InfluxDBLogger(
        uri=test_url,
        token="abc123",
        check_health=False,
    )

    assert db_backend.url == "https://a.com:1234"
    assert db_backend.org == "myorg"
    assert db_backend.bucket == "mybucket"
    assert db_backend.precision == "myprecision"
    assert db_backend._get_write_url() == test_url
