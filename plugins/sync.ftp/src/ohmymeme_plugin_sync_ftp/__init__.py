import logging
import os
import ssl
from ftplib import FTP, FTP_TLS, error_perm

from .config import Plugin, SyncError, protect_backend, validate_sync_config

logger = logging.getLogger(__name__)


@protect_backend
class FtpBackend:
    def __init__(self, config, secrets):
        # Each connection owns its immutable config and operation secret accessor.
        self.config = validate_sync_config("sync.ftp", config)
        self.secrets = secrets
        self.ftp = None

    def connect(self):
        # FTPS retains certificate verification and protected-data defaults.
        self._close_connection()
        password = self.secrets.get("password") or ""
        ftp = None
        try:
            if self.config.tls:
                context = ssl.create_default_context(cafile=self.config.tls_ca or None)
                ftp = FTP_TLS(context=context)
            else:
                ftp = FTP()
            ftp.connect(self.config.host, self.config.port, timeout=15)
            if self.config.user:
                ftp.login(self.config.user, password)
            else:
                ftp.login()
            ftp.encoding = "utf-8"
            if self.config.tls and self.config.tls_protect_data:
                ftp.prot_p()
            self.ftp = ftp
        except Exception as error:
            if ftp is not None:
                ftp.close()
            raise SyncError("FTP connect failed: %s" % error) from error

    def ensure_remote_dir(self, path):
        # Create remote parents using the existing absolute FTP path convention.
        sofar = ""
        for part in self._path(path).strip("/").split("/"):
            if not part:
                continue
            sofar += "/" + part
            try:
                self.ftp.cwd(sofar)
            except error_perm:
                self.ftp.mkd(sofar)
                self.ftp.cwd(sofar)

    def _path(self, path):
        # SDK 的远端路径相对连接根，插件独立应用自己的目录设置。
        root = self.config.path.strip("/")
        return "/" + "/".join(filter(None, (root, path.lstrip("/"))))

    def upload_file(self, local_path, remote_path):
        # The host supplies only an operation staging path.
        try:
            with open(local_path, "rb") as stream:
                self.ftp.storbinary("STOR %s" % self._path(remote_path), stream)
            return True
        except Exception:
            logger.warning("FTP 上传失败")
            return False

    def download_file(self, remote_path, local_path):
        # Download bytes without interpreting host files or manifests.
        temporary = local_path.with_suffix(local_path.suffix + ".tmp")
        try:
            local_path.parent.mkdir(parents=True, exist_ok=True)
            with open(temporary, "wb") as stream:
                self.ftp.retrbinary("RETR %s" % self._path(remote_path), stream.write)
            os.replace(temporary, local_path)
            return True
        except Exception:
            temporary.unlink(missing_ok=True)
            logger.warning("FTP 下载失败")
            return False

    def file_exists(self, path):
        # Preserve the legacy unavailable/missing false result.
        try:
            self.ftp.size(self._path(path))
            return True
        except Exception:
            return False

    def delete_file(self, path):
        # A 550 is idempotent only when the parent listing confirms absence.
        remote = self._path(path)
        try:
            self.ftp.delete(remote)
            return True
        except error_perm as error:
            if not str(error).startswith("550"):
                return False
            parent, _, name = remote.rpartition("/")
            try:
                siblings = {entry.casefold() for entry, _ in self.ftp.mlsd(parent or "/")}
            except Exception:
                return False
            return name.casefold() not in siblings
        except Exception:
            return False

    def list_files(self, path):
        # Listing errors must propagate, not resemble an empty remote.
        names = []
        remote = self._path(path)
        try:
            self.ftp.retrlines("NLST %s" % remote, names.append)
        except error_perm as error:
            if not str(error).startswith("550"):
                raise
            return self._list_after_nlst_failure(remote, error)
        return [n.split("/")[-1] for n in names if n and not n.endswith("/")]

    def _list_after_nlst_failure(self, remote, original_error):
        # A 550 can also mean an empty directory or missing listing permission.
        candidate, missing_child = remote.rstrip("/") or "/", None
        while True:
            try:
                entries = list(self.ftp.mlsd(candidate))
            except error_perm as error:
                if candidate == "/" or not str(error).startswith("550"):
                    raise
                parent, _, missing_child = candidate.rpartition("/")
                candidate = parent or "/"
                continue
            if missing_child is None:
                return [
                    name for name, facts in entries
                    if facts.get("type") not in {"dir", "cdir", "pdir"}
                ]
            if missing_child.casefold() in {name.casefold() for name, _ in entries}:
                raise original_error
            return []

    def test_connection(self):
        # FTP login already performs the legacy connection probe.
        self.ftp.voidcmd("NOOP")

    def clear_directory_cache(self):
        # FTP 不保留跨 run 的目录缓存。
        pass

    def close(self):
        # 关闭后撤销本会话的凭据快照，重复关闭仍安全。
        try:
            self._close_connection()
        finally:
            if isinstance(self.secrets, dict):
                self.secrets.clear()

    def _close_connection(self):
        # Failed QUIT still closes the control socket.
        ftp, self.ftp = self.ftp, None
        if ftp is not None:
            try:
                ftp.quit()
            except Exception:
                ftp.close()


def create_plugin():
    # Entry-point factory has no host implementation dependency.
    return Plugin(FtpBackend)
