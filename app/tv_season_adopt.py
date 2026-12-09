"""Adopt one untracked season folder in season Holding so the auditor tracks it like a staged season.

Nothing is moved. The folder gets a tracking record (with a fresh grace period starting now) and the
season is set to unmonitored in Sonarr so it is not searched for again while it sits outside the show.
Every check runs under the worker lock; a retained operation, Dry Run, an unverifiable show or Sonarr
stops the action. A failure after Sonarr was unmonitored leaves the season unmonitored (the cautious state).
"""
from datetime import datetime, timezone
import os
from pathlib import Path
import stat

from app.arr_catalog import ArrCatalogGET, canonical_arr_record_path, catalog_paths_by_folder
from app.arr_import_service import media_fingerprint
from app.filesystem_paths import _canonical, _open_directory, scan_held_directory
from app.json_arr_import_service import values as policy_values
from app.json_readonly_scan import _bool
from app.json_scan_control import _control
from app.json_tracking_store import JsonTrackingStore
from app.sonarr_season_monitoring import SonarrSeasonMonitoring
from app.title_identity import validate_title_folder
from app.tracking_schema import has_pending_extension
from app.tv_season_move import ARCHIVE, SEASON_FOLDER
from app.tv_season_review import _inventory, season_holding_root
from app.json_worker_cycle import stage_paths


class AdoptRefused(Exception):
    """args[0] is a stable reason code."""


def adopt_season(*, title, name, settings=None, monitoring_factory=SonarrSeasonMonitoring):
    try:
        validate_title_folder(title)
    except ValueError:
        raise AdoptRefused('selection_invalid') from None
    match = SEASON_FOLDER.fullmatch(name) if isinstance(name, str) else None
    if not match or int(match[1]) < 1:
        raise AdoptRefused('selection_invalid')
    season = int(match[1])
    values = policy_values(settings)
    if _bool(values, 'DRY_RUN', 'true'):
        raise AdoptRefused('dry_run')
    if not _bool(values, 'ENABLE_TV_SEASON_RETENTION', 'false'):
        raise AdoptRefused('season_retention_off')
    try:
        holding = season_holding_root(values)
        local, remote = stage_paths(values, 'TV')
    except (ValueError, KeyError, RuntimeError):
        raise AdoptRefused('library_unavailable') from None
    key = f'TV/{title}/{season}'
    store = JsonTrackingStore(values.get('STATE_FILE', '/app/logs/auditor_state.json'))
    with store.session() as session:
        state = session.state
        if (_control(state)['journal'] is not None or state.get('arr_sync_pending')
                or has_pending_extension(state)):
            raise AdoptRefused('pending_operation')
        archive = state.setdefault(ARCHIVE, {})
        if not isinstance(archive, dict) or key in archive or any(
                existing.startswith(f'TV/{title}/') and isinstance(record, dict) and record.get('name') == name
                for existing, record in archive.items()):
            raise AdoptRefused('already_tracked')
        try:
            stage, (_, active_seasons) = _inventory(local, title)
        except (OSError, RuntimeError):
            raise AdoptRefused('show_unverified') from None
        if season in active_seasons:
            raise AdoptRefused('season_in_show')
        show = holding / title
        try:
            parent = _open_directory(str(show))
        except OSError:
            raise AdoptRefused('folder_missing') from None
        try:
            try:
                witness = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            except OSError:
                raise AdoptRefused('folder_missing') from None
            try:
                info = os.fstat(witness)
                if not stat.S_ISDIR(info.st_mode):
                    raise AdoptRefused('folder_missing')
                with scan_held_directory(parent) as entries:
                    same_number = [entry.name for count, entry in enumerate(entries, 1)
                                   if count <= 1000 and SEASON_FOLDER.fullmatch(entry.name)
                                   and int(SEASON_FOLDER.fullmatch(entry.name)[1]) == season]
                if same_number != [name]:
                    raise AdoptRefused('season_ambiguous')
                fingerprint, file_count = media_fingerprint(witness)
                expected_path = remote[stage] + '/' + title
                catalog = ArrCatalogGET(service='sonarr', base_url=values.get('SONARR_URL', ''),
                                        token=values.get('SONARR_API_KEY', ''))()
                if catalog_paths_by_folder(lambda: catalog).get(title) != [expected_path]:
                    raise AdoptRefused('sonarr_unverified')
                series_id = next(row['id'] for row in catalog
                                 if canonical_arr_record_path(row['path']) == expected_path)
                monitoring = monitoring_factory(base_url=values.get('SONARR_URL', ''),
                                                token=values.get('SONARR_API_KEY', ''), source_path=expected_path,
                                                title_folder=title, series_id=series_id, season=season)
                previous = monitoring.read()
                if type(previous) is not bool:
                    raise AdoptRefused('sonarr_unverified')
                if previous:
                    monitoring.set(False, expected=True)
                    if monitoring.read() is not False:
                        raise AdoptRefused('sonarr_unverified')
                record = {'name': name, 'active_parent': str(Path(_canonical(str(Path(local[stage]) / title)))),
                          'holding_parent': str(Path(_canonical(str(show)))),
                          'identity': [info.st_dev, info.st_ino], 'previous_monitoring': previous,
                          'sonarr_series_id': series_id, 'sonarr_path': monitoring.source_path,
                          'sonarr_endpoint': monitoring.endpoint_identity,
                          'staged_at': datetime.now(timezone.utc).isoformat(),
                          'media_fingerprint': fingerprint, 'media_files': file_count}
                session.verify()
                archive[key] = record
                session.checkpoint()
                session.verify()
            finally:
                os.close(witness)
        finally:
            os.close(parent)
    return {'status': 'season_adopted', 'title': title, 'season': season, 'media_moved': False}
