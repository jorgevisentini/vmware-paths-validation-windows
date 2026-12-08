"""
vcenter_config.py

Modulo utilitario compartilhado pelos scripts de vmware-paths-validation:
- Leitura do arquivo de configuracao (vmware-paths-validation.conf)
- Cifragem/decifragem da senha do vCenter via DPAPI (Windows Data Protection API)
- Conexao/desconexao com o vCenter via pyVmomi

A senha e armazenada de duas formas no arquivo de configuracao:
- 'password'     : texto claro, preenchido manualmente pelo usuario.
- 'password_enc' : senha cifrada via DPAPI (base64), preenchida automaticamente.

Ao ser utilizada, uma senha em texto claro presente em 'password' e cifrada e
gravada em 'password_enc', e o campo 'password' e limpo no arquivo, mantendo
todos os comentarios/formatacao originais intactos.
"""

from __future__ import annotations

import base64
import configparser
import ctypes
import getpass
import re
import ssl
import sys
from ctypes import wintypes
from pathlib import Path

from pyVim.connect import Disconnect, SmartConnect

DEFAULT_CONFIG_FILE = Path(__file__).resolve().parent / "vmware-paths-validation.conf"


# --------------------------------------------------------------------------
# DPAPI (Windows Data Protection API)
# --------------------------------------------------------------------------
class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _to_blob(data: bytes):
    buf = ctypes.create_string_buffer(data, len(data))
    blob = _DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    return blob, buf


def _win_dlls():
    """
    Carrega crypt32/kernel32 com use_last_error=True: sem isso,
    ctypes.get_last_error() sempre retorna 0 e a mensagem de erro do DPAPI
    (ex: senha cifrada por outro usuario/maquina) fica sem significado.
    """
    return (
        ctypes.WinDLL("crypt32", use_last_error=True),
        ctypes.WinDLL("kernel32", use_last_error=True),
    )


def dpapi_protect(plaintext: str) -> str:
    """Cifra uma string com o DPAPI do usuario/maquina atual e retorna base64."""
    crypt32, kernel32 = _win_dlls()

    blob_in, _buf = _to_blob(plaintext.encode("utf-8"))
    blob_out = _DATA_BLOB()

    if not crypt32.CryptProtectData(
        ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)
    ):
        raise ctypes.WinError(ctypes.get_last_error())

    try:
        encrypted = ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)

    return base64.b64encode(encrypted).decode("ascii")


def dpapi_unprotect(ciphertext_b64: str) -> str:
    """Decifra uma string base64 cifrada com o DPAPI do usuario/maquina atual."""
    crypt32, kernel32 = _win_dlls()

    blob_in, _buf = _to_blob(base64.b64decode(ciphertext_b64))
    blob_out = _DATA_BLOB()

    if not crypt32.CryptUnprotectData(
        ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)
    ):
        raise ctypes.WinError(ctypes.get_last_error())

    try:
        decrypted = ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)

    return decrypted.decode("utf-8")


# --------------------------------------------------------------------------
# Configuracao
# --------------------------------------------------------------------------
def load_config(config_path: Path = DEFAULT_CONFIG_FILE) -> configparser.ConfigParser:
    config_path = Path(config_path)
    if not config_path.is_file():
        raise FileNotFoundError(
            f"Arquivo de configuracao nao encontrado: {config_path}\n"
            f"Copie '{config_path.name}.example' para '{config_path.name}' e preencha host e user."
        )

    # interpolation=None: sem isso, uma senha contendo '%' (ex: 'Abc%123')
    # gera InterpolationSyntaxError ao ser lida.
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(config_path, encoding="utf-8")
    return parser


def get_debug_level(config: configparser.ConfigParser) -> int:
    return config.getint("options", "debug_level", fallback=1)


def get_verify_ssl(config: configparser.ConfigParser) -> bool:
    """[options].verify_ssl: valida o certificado TLS do vCenter (padrao: false, aceita autoassinado)."""
    return config.getboolean("options", "verify_ssl", fallback=False)


def _key_prefix(prefix: str, value: str) -> str:
    """Garante um espaco entre 'chave =' e o valor (ex: linha 'password_enc =' sem espaco final)."""
    if value and not prefix.endswith((" ", "\t")):
        return prefix + " "
    return prefix


def _replace_password_fields(config_path: Path, new_plain: str, new_enc: str) -> None:
    """
    Atualiza apenas as linhas 'password = ...' e 'password_enc = ...' da
    secao [vcenter] do arquivo de configuracao, preservando comentarios e
    demais linhas. Aceita '=' ou ':' como separador (como o configparser).

    Se a linha 'password_enc' nao existir na secao, ela e criada logo apos
    'password' (ou no fim da secao) — caso contrario o campo 'password' seria
    limpo sem que a senha cifrada fosse gravada, perdendo a senha.
    """
    # read_text/write_text usam modo texto (newlines universais): as quebras
    # sao lidas como '\n' e gravadas no padrao da plataforma.
    lines = config_path.read_text(encoding="utf-8").splitlines(keepends=True)
    default_newline = "\n"

    section_re = re.compile(r"^\s*\[([^\]]+)\]\s*$")
    password_re = re.compile(r"^(\s*password\s*[=:]\s*).*$", re.IGNORECASE)
    password_enc_re = re.compile(r"^(\s*password_enc\s*[=:]\s*).*$", re.IGNORECASE)

    current_section = None
    vcenter_last_idx = None
    password_idx = None
    enc_written = False

    for idx, line in enumerate(lines):
        stripped = line.rstrip("\r\n")
        newline = line[len(stripped):]

        section_match = section_re.match(stripped)
        if section_match:
            current_section = section_match.group(1).strip().lower()
            if current_section == "vcenter":
                vcenter_last_idx = idx
            continue
        if current_section != "vcenter":
            continue
        if stripped.strip():
            vcenter_last_idx = idx

        enc_match = password_enc_re.match(stripped)
        if enc_match:
            lines[idx] = f"{_key_prefix(enc_match.group(1), new_enc)}{new_enc}{newline}"
            enc_written = True
            continue
        plain_match = password_re.match(stripped)
        if plain_match:
            lines[idx] = f"{_key_prefix(plain_match.group(1), new_plain)}{new_plain}{newline}"
            password_idx = idx

    if not enc_written:
        if vcenter_last_idx is None:
            raise ValueError(f"Secao [vcenter] nao encontrada em {config_path}")
        insert_at = (password_idx if password_idx is not None else vcenter_last_idx) + 1
        previous = lines[insert_at - 1]
        if not previous.endswith("\n"):
            lines[insert_at - 1] = previous + default_newline
        lines.insert(insert_at, f"password_enc = {new_enc}{default_newline}")

    config_path.write_text("".join(lines), encoding="utf-8")


def _prompt_password(user: str, host: str) -> str:
    """Solicita a senha do vCenter no console (sem eco). Falha se nao houver console interativo."""
    if not (sys.stdin and sys.stdin.isatty()):
        raise ValueError(
            "Nenhuma senha no arquivo de configuracao e o console nao e interativo "
            "para solicita-la (preencha 'password' em [vcenter])."
        )
    try:
        password = getpass.getpass(f"Senha do vCenter para {user}@{host}: ")
    except (EOFError, KeyboardInterrupt):
        password = ""
    if not password:
        raise ValueError("Nenhuma senha informada.")
    return password


def get_credentials(
    config: configparser.ConfigParser, config_path: Path = DEFAULT_CONFIG_FILE
) -> tuple[str, int, str, str]:
    """
    Retorna (host, port, user, password).

    Ordem de obtencao da senha:
      1. 'password' em texto claro preenchido: usa essa senha (tem prioridade,
         permitindo trocar a senha sem limpar 'password_enc' manualmente).
      2. 'password_enc' preenchido: decifra via DPAPI.
      3. Nenhum dos dois: solicita a senha de forma interativa (getpass, sem
         eco no terminal) — apenas se o console for interativo.
    Nos casos 1 e 3 a senha e cifrada via DPAPI e persistida em
    'password_enc', e o campo 'password' e limpo no arquivo.
    """
    config_path = Path(config_path)
    host = config.get("vcenter", "host", fallback="").strip()
    port = config.getint("vcenter", "port", fallback=443)
    user = config.get("vcenter", "user", fallback="").strip()
    if not host or not user:
        raise ValueError(f"Preencha 'host' e 'user' em [vcenter] no arquivo {config_path}.")

    plain_password = config.get("vcenter", "password", fallback="").strip()
    encrypted_password = config.get("vcenter", "password_enc", fallback="").strip()

    if encrypted_password and not plain_password:
        return host, port, user, dpapi_unprotect(encrypted_password)

    password = plain_password or _prompt_password(user, host)
    new_enc = dpapi_protect(password)
    _replace_password_fields(config_path, new_plain="", new_enc=new_enc)
    config.set("vcenter", "password", "")
    config.set("vcenter", "password_enc", new_enc)

    return host, port, user, password


# --------------------------------------------------------------------------
# Conexao com o vCenter
# --------------------------------------------------------------------------
def connect(host: str, port: int, user: str, password: str, verify_ssl: bool = False):
    """Abre uma sessao com o vCenter e retorna o ServiceInstance (si)."""
    if verify_ssl:
        ssl_context = ssl.create_default_context()
    else:
        ssl_context = ssl._create_unverified_context()

    return SmartConnect(host=host, user=user, pwd=password, port=port, sslContext=ssl_context)


def disconnect(service_instance) -> None:
    if service_instance is not None:
        Disconnect(service_instance)
