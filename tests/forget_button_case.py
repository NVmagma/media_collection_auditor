"""Render the Review page with one forgettable record, using test data only."""
from dashboard_workspace_case import render_workspace

if __name__ == '__main__':
    import sys
    from pathlib import Path
    response = render_workspace(admin=True, workspace='Review')
    assert response.status_code == 200 and b'class="forget-missing"' in response.data
    Path(sys.argv[1]).write_bytes(response.data)
