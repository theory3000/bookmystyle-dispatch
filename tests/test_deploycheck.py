import requests

from bms_dispatch import deploycheck

CHECK = {"project": "ai-booking-app-456507", "region": "us-central1",
         "service": "ai-booking-web", "commit_label": "commit"}
NAME = "projects/ai-booking-app-456507/locations/us-central1/services/ai-booking-web"


class _R:
    def __init__(self, body, status=200):
        self.body, self.status_code = body, status

    def json(self):
        return self.body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


class _S:
    def __init__(self, routes):
        self.routes, self.urls = routes, []

    def get(self, url, headers=None, timeout=None):
        self.urls.append(url)
        for frag, resp in self.routes.items():
            if url.endswith(frag):
                return resp
        return _R({}, 404)


def run(svc, rev=None):
    s = _S({"/services/ai-booking-web": _R(svc),
            "/revisions/ai-booking-web-00042-abc": _R(rev or {"labels": {"commit": "f00d123"}})})
    return deploycheck.serving_commit(CHECK, session=s, token_fn=lambda _s: "tok"), s


def test_reads_the_label_on_the_revision_taking_all_traffic():
    got, s = run({"name": NAME, "trafficStatuses": [{"revision": "ai-booking-web-00042-abc", "percent": 100}]})
    assert got == "f00d123"
    assert s.urls[1].endswith(f"{NAME}/revisions/ai-booking-web-00042-abc")


def test_latest_ready_traffic_resolves_the_revision_name():
    got, _ = run({"name": NAME, "latestReadyRevision": f"{NAME}/revisions/ai-booking-web-00042-abc",
                  "trafficStatuses": [{"type": "TRAFFIC_TARGET_ALLOCATION_TYPE_LATEST", "percent": 100}]})
    assert got == "f00d123"


def test_split_traffic_is_not_live():
    got, _ = run({"name": NAME, "trafficStatuses": [
        {"revision": "a", "percent": 90}, {"revision": "ai-booking-web-00042-abc", "percent": 10}]})
    assert got is None


def test_missing_label_or_api_error_is_none_never_live():
    got, _ = run({"name": NAME, "trafficStatuses": [{"revision": "ai-booking-web-00042-abc", "percent": 100}]},
                 rev={"labels": {}})
    assert got is None
    s = _S({"/services/ai-booking-web": _R({}, 403)})
    assert deploycheck.serving_commit(CHECK, session=s, token_fn=lambda _s: "tok") is None
