"""Shared, explicit descriptions of cached data and historical connection evidence."""
from datetime import datetime, timezone, timedelta
import json
import time


def interval(kind, config):
    return config.get('interval_seconds',300 if kind=='qq' or config.get('module') in ('chat','calendar') else 900)


def cache_read():
    return {'read_mode':'cache','provider_contacted':False}


def freshness(status, last_success, seconds):
    age=None
    if last_success:
        age=max(0,(datetime.now(timezone.utc)-datetime.fromisoformat(last_success)).total_seconds())
    effective=status
    if status in ('ok','partial') and (age is None or age>seconds*2):
        effective='stale'
    return {'status':effective,'last_success':last_success,'age_seconds':None if age is None else int(age),
            'freshness':'never_synced' if age is None else 'stale' if effective=='stale' else
                        'unavailable' if status in ('blocked','disabled','pending') else 'recent',
            'poll_interval_seconds':seconds,'stale_after_seconds':seconds*2}


def collection_status(db, row, can_count=True):
    """Caller must select authorized collections before invoking this function."""
    source=row['id']
    collection=row['collection']
    config=json.loads(row['config'])
    sync=freshness(row['status'] if row['enabled'] else 'disabled',row['last_success'],interval(row['kind'],config))
    sync.update(error=row['error'],last_completed_at=row['last_completed'])
    readable=bool(row['enabled'] and row['authorized'] and row['status'] not in ('blocked','disabled','pending'))
    job=db.execute('SELECT cursor,lease_until,failures,due FROM jobs WHERE source=? AND collection=?',(source,collection)).fetchone()
    cursor=json.loads(job['cursor']) if job else {}
    if job and job['lease_until']>time.time():
        cycle='running'
    elif cursor.get('pending') or cursor.get('queue') or cursor.get('enrich') or cursor.get('page_token'):
        cycle='incomplete'
    else:
        cycle='idle' if row['last_completed'] else 'completion_not_recorded'
    sync.update(cycle_state=cycle,failures=job['failures'] if job else 0,
                next_due_at=datetime.fromtimestamp(job['due'],timezone.utc).isoformat() if job and job['due'] else None)
    stats={'record_count':None,'earliest_occurred_at':None,'latest_occurred_at':None,'unknown_time_count':None}
    if readable and can_count:
        stats=dict(db.execute('''SELECT count(*) record_count,min(occurred_at) earliest_occurred_at,
            max(occurred_at) latest_occurred_at,coalesce(sum(occurred_at IS NULL),0) unknown_time_count
            FROM items WHERE source=? AND collection=? AND visibility='active' ''',(source,collection)).fetchone())
    module=config.get('module')
    docs=row['kind']=='feishu' and module in ('docx','folder','wiki')
    basis=datetime.fromisoformat(row['last_success']) if row['last_success'] else None
    temporal={'mode':'current_document_versions' if docs else 'rolling_window',
              'lookback_days':None if docs else 90,'lookahead_days':90 if module=='calendar' else 0,
              'window_basis':'last_successful_page','window_basis_at':row['last_success'],
              'nominal_start':(basis-timedelta(days=90)).isoformat() if basis and not docs else None,
              'nominal_end':(basis+timedelta(days=90 if module=='calendar' else 0)).isoformat() if basis and not docs else None,
              'note':'Configured ingestion policy, not proof of complete coverage; retained records can be older.'}
    probe=db.execute('SELECT result,checked_at,provider_contacted FROM diagnostics WHERE source=? AND collection=?',
                     (source,collection)).fetchone()
    connection={'status':'not_checked','checked_at':None,'provider_contacted':False,'scope':'selected_collection',
                'note':'Historical probe only; this response does not contact the provider.'}
    if probe:
        connection.update(status=probe['result'],checked_at=probe['checked_at'],provider_contacted=bool(probe['provider_contacted']))
    return {'id':source,'kind':row['kind'],'label':row['label'],'collection':collection,
            'status':sync['status'],'last_success':row['last_success'],'error':row['error'],
            'cache_available':readable and can_count,'sync':sync,'connection_check':connection,
            'coverage':{'selected_collection':collection,'collection_type':'mail_folder' if row['kind']=='qq' else
                        'repository' if row['kind']=='github' else module or row['kind'],
                        'entire_account':False,'time_range':temporal,**stats,
                        'counts_scope':'authorized_active_cache_only','attachments':{'metadata':True,'content_downloaded':False,
                        'content_searchable':False,'note':'Metadata only where provided by connector; not an attachment completeness guarantee.'}},
            **cache_read()}
