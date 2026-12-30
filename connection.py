"""Keep the link to Tekla working when Tekla is restarted under a running server.

The Open API connects once and keeps that link. After a Tekla restart it still
reports a connection, but every read fails with "Cannot find remote object".
An AI app keeps this server running for hours, so the server has to notice and
connect again by itself.
"""

# The .NET names are imported inside the functions: they exist only once
# server.py has pointed Python at the Tekla folder.


def reconnect() -> None:
    """Make each loaded Tekla assembly set up its link again."""
    from System import AppDomain
    from System.Reflection import BindingFlags

    static = BindingFlags.Static | BindingFlags.Public | BindingFlags.NonPublic
    for assembly in AppDomain.CurrentDomain.GetAssemblies():
        if not assembly.GetName().Name.startswith("Tekla"):
            continue
        for namespace in ("TeklaStructuresInternal", "ModelInternal",
                          "DrawingInternal", "CatalogInternal"):
            proxy = assembly.GetType(f"Tekla.Structures.{namespace}.DelegateProxy")
            setup = proxy.GetMethod("Initialize", static) if proxy else None
            if setup:
                setup.Invoke(None, None)


def read_model() -> None:
    from Tekla.Structures.Model import Model

    Model().GetInfo()


def check(read=read_model, repair=reconnect) -> None:
    """Try a cheap read, and reconnect if it fails.

    This runs before a tool does anything, so no change is ever sent twice.
    """
    try:
        read()
    except Exception:
        try:
            repair()
        except Exception:
            pass    # the tool that follows reports what is wrong with Tekla
