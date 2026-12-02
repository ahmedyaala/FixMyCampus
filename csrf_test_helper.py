import re


class CsrfClient:
    """Test-client wrapper that fetches a genuine CSRF token from HTML forms without disabling CSRF."""

    def __init__(self, inner_client):
        self._client = inner_client
        self._token = None

    def refresh_csrf(self, preferred_path=None):
        probes = ([preferred_path] if preferred_path else []) + [
            "/report",
            "/grievance/staff",
            "/admin/login",
            "/student/login",
            "/staff/login",
        ]
        for probe in probes:
            resp = self._client.get(probe)
            if resp.status_code == 200:
                html = resp.data.decode("utf-8", errors="ignore")
                match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
                if match:
                    self._token = match.group(1)
                    return self._token
        return ""

    def post(self, path, *args, **kwargs):
        headers = dict(kwargs.pop("headers", {}) or {})
        has_header = any(k.lower() == "x-csrftoken" for k in headers)
        data = kwargs.get("data")
        has_form_token = isinstance(data, dict) and "csrf_token" in data
        if not has_header and not has_form_token:
            if not self._token:
                self.refresh_csrf()
            headers["X-CSRFToken"] = self._token
        kwargs["headers"] = headers
        return self._client.post(path, *args, **kwargs)

    def __enter__(self):
        self._client.__enter__()
        return self

    def __exit__(self, *args):
        return self._client.__exit__(*args)

    def __getattr__(self, name):
        return getattr(self._client, name)
