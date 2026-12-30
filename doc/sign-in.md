# Sign-in methods

**Administration → Sign-in methods** lists the ways users can sign in. Each can be added, tested, turned on and off, and deleted there, by superusers. All of them, the panel's own users too, go through the same framework, so the lock after wrong passwords, two-factor sign-in, passkeys, last days and the log hold for every one.

| Method | What it does |
| --- | --- |
| **Internal users** | Users whose password the panel keeps. Always there, and can be turned off |
| **LDAP or Active Directory** | Users sign in with the name and password of your directory. Its groups can say who may use the panel, and which internal groups they are in. Several servers are possible |
| **OpenID Connect** | Single sign-on with a provider such as Keycloak, Authentik, Microsoft Entra ID or Google. Each has a button on the sign-in page |

**Test** asks the server with what the form says, before it is saved. Write a user's name to see whether they are found and may sign in. The password of a service account, a client secret and a shared secret are [encrypted](configuration.md) in the database and are never shown again.

## Whose account it is

- **First sign-in:** the panel makes an account and puts it in the **Groups for new users**. Turn off **Make an account at the first sign-in** to let in only those who have an account.
- **User name or e-mail address:** both work, for internal users and for directories. A directory is asked for the address as `mail`, and with Active Directory as `userPrincipalName` too; the account always gets the directory's user name. An address that two users share works for neither. Wrong passwords count together, whichever is written.
- **A name that is taken:** a panel user of the same name is not taken over. **Join a panel user of the same name** allows it, for a server where nobody can choose their own user name. An administrator who has a password in the panel is never joined by LDAP.
- **Your own account:** a user with a password in the panel chooses **Connect** under **Other ways to sign in** on their profile and writes their password of the directory. The names must be the same in both. They can then sign in with either, and the directory's groups change nothing for the account.
- **Where a password goes:** a user who has a password in the panel is checked there. Other names go to the methods the user belongs to, and names nobody has go to every LDAP method that makes accounts, in the order they were added.
- **An account that also has a password in the panel** stays the panel's to manage: the server's groups change nothing for it.

## Directory groups and internal groups

In the settings of an LDAP or OpenID Connect method, a table maps groups of the directory or provider to groups of the panel, a line each:

| Directory group | Internal group |
| --- | --- |
| `CN=molnheim-operators,OU=Groups,DC=example,DC=com` | Virtual machine administrators |
| `CN=molnheim-auditors,OU=Groups,DC=example,DC=com` | Auditors |
| `CN=molnheim-superusers,OU=Groups,DC=example,DC=com` | Superuser |

- **The internal group** says what its members may do: it holds roles and the part of the inventory they are for. Nothing of that is set in the directory.
- **Choose from the directory…** lists the groups of an LDAP server: search, tick those you want, choose the internal group and add them. With **Same name, made if there is none** each gets an internal group of its own name; give a new one its roles and inventory afterwards. Some servers give only the first few hundred groups; write a narrower part of the directory under **Where the groups are** to find others.
- **At each sign-in** the user is put in the internal groups that theirs are mapped to, and taken out of those they no longer are. Internal groups that are not in the table stay as you set them by hand. A change in the directory therefore counts from the user's next sign-in; block the user in the panel to end their access at once.
- **Names:** LDAP groups are known by their whole name, as two can share a short one. Groups in groups count with Active Directory. For OpenID Connect, write the names as the provider sends them; Microsoft Entra ID sends object IDs unless you set it to send names.
- **Test** with a user's name tells which internal groups they get.

A simple start is one directory group for each internal group you use, and one for those who may use the panel at all:

| Directory group | For |
| --- | --- |
| `molnheim-users` | **Group that may use the panel**: put the other groups in it |
| `molnheim-superusers` | Superuser: the few who run the panel |
| `molnheim-vm-admins` | Virtual machine administrators |
| `molnheim-auditors` | Auditors: may look, and change nothing |

## Turning one off

Users who have no other way in are signed out at once, and their API tokens and passkeys stop working until it is on again. Deleting a method also deletes those tokens and passkeys; the accounts stay.

There is always a way in: superusers with a password in the panel can sign in even when **Internal users** is off, and the panel refuses a change after which no administrator could.

## In the server's configuration

LDAP and one OpenID Connect provider can be set in `.env` instead, see [LDAP](ldap.md) and [Single sign-on](sso.md). They are listed here too, but changed only there. To move an LDAP server from `.env` to this page, add it here with **Join a panel user of the same name**, let the users sign in, and then remove it from `.env`.

## Active Directory

- **Server:** `ldaps://dc1.example.com`. For a certificate of your own authority, put the authority's certificate in `config/ca`, see [configuration](configuration.md).
- **Service account:** an ordinary user is enough; it only reads.

