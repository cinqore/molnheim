# Large environments

Molnheim changes how it works above 500 hosts and VMs together: lists are by cluster or by search, the inventory reads a branch as you open it, and the overviews show what the monitor last read instead of asking every host. There is nothing to turn on. It was tried with 2,300 hosts and 23,000 VMs in 293 clusters, on SQLite and on PostgreSQL. The slowest pages, such as the dashboard and Health, took one to three seconds there, and most others less than one.

## Choose PostgreSQL

SQLite is enough for a few dozen hosts. With **more than about 50 hosts or 1,000 VMs, use PostgreSQL**: SQLite lets one process write at a time, and the monitor writes a reading for every host and VM every five minutes.

Choose before the first start. Changing the setting later does not move the data. Put this in `.env`:

```sh
MOLNHEIM_DATABASE=postgresql
MOLNHEIM_DB_HOST=db.example.com
MOLNHEIM_DB_NAME=molnheim
MOLNHEIM_DB_USER=molnheim
MOLNHEIM_DB_PASSWORD='a long password'
```

### Connections

| What uses them | Connections at most |
| --- | --- |
| The monitor, which reads up to 64 hosts at once | 64 |
| Jobs, up to 16 at once | 16 |
| Pages: 4 processes of 4 threads | 16 |
| Periodic tasks, backups and commands | a few |

That is about 100, which is also all that PostgreSQL allows as it comes. Set `max_connections = 200` in `postgresql.conf` and restart PostgreSQL. If you give the panel more processes with `GUNICORN_CMD_ARGS="--workers N"`, add 4 for each.

### Disk space

Readings are kept every five minutes for a week, then hourly for 60 days, then daily for a year. Count on about 1 GB for every 1,000 VMs, and as much again free for maintenance. Put the database on an SSD.

## See whether the monitor keeps up

**Administration → System health → Monitor** tells how long ago the hosts were read. Each host is read every five minutes. If hosts that answer were read much longer ago than that, the monitor does not keep up: give the panel more processors, and look for slow hosts under **Health**.

## The first days

The resource forecast of many hosts is made from finished days, which the worker sums up in the background. After an update it takes some minutes until the earlier days are there. A cluster or a single host is read directly and also has today.

## Divide the inventory

- Keep clusters small, up to a few dozen hosts. Lists, balancing and storage are shown by cluster.
- Give each cluster an organization and a site, so the dashboard can lead down to it.
- Give [groups of users](permissions.md) the clusters they work with instead of single VMs.
