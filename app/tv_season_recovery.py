"""Confirm a completed season move using folder checks and fresh GET requests."""
from contextlib import ExitStack
from datetime import datetime, timezone
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
import re

from app.arr_import_service import ArrImportError, media_fingerprint
from app.atomic_rename import rename_directory_noreplace_at
from app.filesystem_paths import _canonical, _open_directory
from app.json_scan_control import _control
from app.mount_identity import assert_rename_mount_binding, capture_rename_mount_binding
from app.sonarr_season_monitoring import SonarrSeasonMonitoring
from app.title_identity import validate_title_folder
from app.tv_season_move import ARCHIVE, SEASON_FOLDER, _identity, verify_season_location


def recover_season(store, *, settings, expected=None, monitoring_factory=SonarrSeasonMonitoring):
    """Confirm a completed move, or cancel one that never happened. Do not repeat it."""
    if expected is not None and (not isinstance(expected, str) or not re.fullmatch('[0-9a-f]{64}', expected)):
        raise ValueError('Fresh season recovery review required')
    with store.session() as session, ExitStack() as stack:
        control = _control(session.state)
        journal = control['journal']
        if journal is None or journal['kind'] != 'tv_season_move' or journal['library'] != 'TV':
            raise RuntimeError('Pending TV season move required')
        title = validate_title_folder(journal['title'])
        details = journal['details']
        record = details['record']
        name, restore = record['name'], details['restore']
        match = SEASON_FOLDER.fullmatch(name)
        if not match or int(match[1]) < 1 or type(restore) is not bool:
            raise RuntimeError('Invalid season intent')
        season = int(match[1])
        key = f'TV/{title}/{season}'
        stamp = datetime.fromisoformat(details['staged_at'])
        archive = session.state.get(ARCHIVE, {})
        if (details['key'] != key or stamp.tzinfo is None or not isinstance(archive, dict)
                or type(record['previous_monitoring']) is not bool
                or (archive.get(key) != record if restore else key in archive)):
            raise RuntimeError('Season tracking changed')
        active, holding = (Path(_canonical(record[field])) for field in ('active_parent', 'holding_parent'))
        if (active.name != title or holding.name != title or active == holding
                or active in holding.parents or holding in active.parents
                or any(path in store.path.parents for path in (active, holding))):
            raise RuntimeError('Invalid season parent paths')
        paths = (holding, active) if restore else (active, holding)
        parents = []
        for path in paths:
            fd = _open_directory(str(path))
            stack.callback(os.close, fd)
            parents.append(fd)
        identities = [_identity(os.fstat(fd)) for fd in parents]
        if identities != details['parent_identities']:
            raise RuntimeError('Journaled season parent changed')
        source, destination = parents
        try:
            os.stat(name, dir_fd=destination, follow_symlinks=False)
            unperformed = False
        except FileNotFoundError:
            unperformed = True
        present, absent = (source, destination) if unperformed else (destination, source)
        witness = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK,
                          dir_fd=present)
        stack.callback(os.close, witness)
        binding = capture_rename_mount_binding(source, destination, witness)

        def verify():
            session.verify()
            for path, identity in zip(paths, identities, strict=True):
                fd = _open_directory(str(path))
                try:
                    if _identity(os.fstat(fd)) != identity:
                        raise RuntimeError('Season parent changed during review')
                finally:
                    os.close(fd)
            assert_rename_mount_binding(binding, source, destination, witness)
            verify_season_location(present, absent, name, season, record['identity'])
            # Cancelling changes nothing, so later edits to an unmoved season do not matter.
            if not unperformed and media_fingerprint(witness) != (details['fingerprint'], details['file_count']):
                raise RuntimeError('Journaled season contents changed')

        verify()
        monitor = monitoring_factory(base_url=settings.get('SONARR_URL', ''),
            token=settings.get('SONARR_API_KEY', ''), source_path=record['sonarr_path'],
            title_folder=title, series_id=record['sonarr_series_id'], season=season)
        wanted = record['previous_monitoring'] if restore else False
        if unperformed:
            # Sonarr must be back to how it was before the attempt: monitored as recorded for
            # a staging, still unmonitored for a restoration.
            wanted = False if restore else record['previous_monitoring']
            if monitor.endpoint_identity != record['sonarr_endpoint']:
                raise RuntimeError('Sonarr connection changed')
            observed = monitor.read()
            if observed is not wanted or monitor.read() is not wanted:
                verify()
                if expected is not None:
                    raise RuntimeError('Season recovery review changed')
                return {'status': 'season_not_moved_sonarr_differs', 'review_fingerprint': '',
                        'season': season, 'restored': restore, 'monitored_wanted': wanted,
                        'required_action': 'fix_sonarr_monitoring',
                        'checked_at': datetime.now(timezone.utc).strftime('%H:%M:%S UTC')}
        elif monitor.endpoint_identity != record['sonarr_endpoint'] or monitor.read() is not wanted or monitor.read() is not wanted:
            raise RuntimeError('Sonarr monitoring outcome could not be verified')
        verify()
        action = 'cancel_unperformed_season_move' if unperformed else 'acknowledge_season_move'
        fingerprint = sha256(json.dumps([session._identity, journal, wanted, action],
                                        sort_keys=True).encode()).hexdigest()
        if expected is None:
            return {'status': 'season_not_moved' if unperformed else 'season_move_reviewed', 'review_fingerprint': fingerprint,
                    'season': season, 'restored': restore, 'required_action': action}
        if not hmac.compare_digest(expected, fingerprint):
            raise RuntimeError('Season recovery review changed')
        if unperformed:
            control['journal'] = None
            session.checkpoint()
            return {'status': 'season_move_cancelled', 'season': season, 'restored': restore}
        os.fsync(source)
        os.fsync(destination)
        verify()
        if restore:
            del archive[key]
        else:
            session.state.setdefault(ARCHIVE, {})[key] = {**record, 'staged_at': details['staged_at'],
                                                       'media_fingerprint': details['fingerprint'],
                                                       'media_files': details['file_count']}
        control['journal'] = None
        session.checkpoint()
        return {'status': 'season_move_reconciled', 'season': season, 'restored': restore}


def tv_season_deletion_review(store):
    """Read-only review of an interrupted `tv_season_delete` journal (roadmap #3).

    Confirms the season-deletion interruption without repeating anything: never
    re-deletes, never purges the isolation folder, never clears the journal,
    never writes state; `session.verify()`; no private paths/secrets. Manual
    review/admin resolution is still required. Use `recover_season` for
    `tv_season_move`, not season deletion.
    """
    with store.session() as session:
        session.verify()
        journal = _control(session.state)['journal']
        if journal is None or journal['kind'] != 'tv_season_delete' or journal['library'] != 'TV':
            raise RuntimeError('Pending TV season deletion required')
        title = validate_title_folder(journal['title'])
        details = journal['details']
        if set(details) != {'key', 'record', 'isolation_folder'}:
            raise RuntimeError('Unrecognized season deletion journal')
        key = details['key']
        record = details['record']
        isolated = details['isolation_folder']
        prefix = f'TV/{title}/'
        if not isinstance(key, str) or not key.startswith(prefix) or not isinstance(record, dict):
            raise RuntimeError('Invalid season deletion intent')
        try:
            season = int(key[len(prefix):])
        except (ValueError, TypeError):
            raise RuntimeError('Invalid season deletion intent') from None
        if season < 1 or key != f'TV/{title}/{season}':
            raise RuntimeError('Invalid season deletion intent')
        name = record.get('name')
        match = SEASON_FOLDER.fullmatch(name) if isinstance(name, str) else None
        if not match or int(match[1]) != season:
            raise RuntimeError('Invalid season deletion intent')
        if not isinstance(isolated, str) or not isolated.startswith('.season-delete-') or '/' in isolated or '\\' in isolated:
            raise RuntimeError('Invalid season isolation folder')
        session.verify()
        return {'schema_version': 1, 'status': 'manual_review', 'read_only': True,
                'media_actions_performed': False, 'kind': 'tv_season_delete', 'library': 'TV',
                'title': title, 'season': season, 'name': name, 'key': key,
                'isolation_folder': isolated, 'phase': journal['phase'],
                'note': 'Interrupted season deletion; not repeated; isolation folder contents are never automatically '
                        'purged; resolve manually after review.'}


def _entry(fd, name):
    """lstat result for one entry of an open directory, or None when it is absent."""
    try:
        return os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return None


def recover_season_deletion(store, *, settings, expected=None):
    """Settle an interrupted season deletion. Never deletes media; only empty folders are removed."""
    from app.tv_season_review import season_holding_root

    if expected is not None and (not isinstance(expected, str) or not re.fullmatch('[0-9a-f]{64}', expected)):
        raise ValueError('Fresh season recovery review required')
    review = tv_season_deletion_review(store)  # Validates the journal.
    with store.session() as session, ExitStack() as stack:
        control = _control(session.state)
        journal = control['journal']
        if journal is None or journal['kind'] != 'tv_season_delete':
            raise RuntimeError('Pending TV season deletion required')
        title, name, key = review['title'], review['name'], review['key']
        isolated, record = journal['details']['isolation_folder'], journal['details']['record']
        archive = session.state.get(ARCHIVE, {})
        holding = season_holding_root(settings) / title
        if (not isinstance(archive, dict) or archive.get(key) != record
                or record.get('holding_parent') != str(holding)):
            raise RuntimeError('Season tracking or Holding path changed')

        def opened(directory, dir_fd=None):
            fd = (_open_directory(directory) if dir_fd is None else
                  os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dir_fd))
            stack.callback(os.close, fd)
            return fd

        parent = opened(str(holding))
        private = opened(isolated, parent) if _entry(parent, isolated) else None
        held = _entry(parent, name)
        moved = _entry(private, name) if private is not None else None
        witness = None
        if held:
            if moved or _identity(held) != record.get('identity'):
                raise RuntimeError('Staged season was replaced')
            action = 'cancel_unperformed_season_delete'
        elif moved:
            if _identity(moved) != record.get('identity'):
                raise RuntimeError('Isolated season was replaced')
            witness = opened(name, private)
            try:
                intact = media_fingerprint(witness) == (record.get('media_fingerprint'), record.get('media_files'))
                action = 'restore_isolated_season'
            except ArrImportError as error:
                if str(error) != 'no_existing_media':
                    raise
                intact, action = False, 'remove_remaining_by_hand'
        else:
            try:
                active = opened(record['active_parent'])
            except FileNotFoundError:
                active = None
            if active is not None and _entry(active, name):
                raise RuntimeError('Season is back in the show folder')
            action = 'record_season_deletion'
        fingerprint = sha256(json.dumps([session._identity, journal, action], sort_keys=True).encode()).hexdigest()
        result = {'season': review['season'], 'required_action': action, 'review_fingerprint': fingerprint,
                  'isolation_folder': str(holding / isolated),
                  'intact': intact if witness is not None else None}
        if expected is None:
            session.verify()
            return {'status': 'season_deletion_reviewed', **result}
        if action == 'remove_remaining_by_hand' or not hmac.compare_digest(expected, fingerprint):
            raise RuntimeError('Season recovery review changed')
        session.verify()
        if action == 'restore_isolated_season':
            binding = capture_rename_mount_binding(private, parent, witness)
            assert_rename_mount_binding(binding, private, parent, witness)
            rename_directory_noreplace_at(private, name, parent, name)
            os.fsync(private)
        if private is not None:
            os.rmdir(isolated, dir_fd=parent)  # Refuses unless empty.
        os.fsync(parent)
        if action == 'record_season_deletion':
            del archive[key]
        control['journal'] = None
        session.checkpoint()
        return {'status': 'season_deletion_settled', **result}
