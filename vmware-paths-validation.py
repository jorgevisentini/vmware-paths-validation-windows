#!/usr/bin/env python3
"""
vmware-paths-validation.py

Conecta ao vCenter (usando vmware-paths-validation.conf) e lista todos os
hosts ESXi de um cluster especifico, gerando um UNICO arquivo HTML
autocontido (sem pastas/paginas separadas) com menu lateral de navegacao:

    Resumo do Host -> <host> (tabela resumo do host + tabela Device x Paths)
    Host -> Storage Adapters -> <adapter> (Devices / Paths)
    Host -> Storage Devices

na pasta 'reports'.

O relatorio gerado embute internamente os dados coletados (devices/paths por
host). Isso permite usa-lo depois como "baseline" para validar uma migracao
de storage (ex: troca de SAN): rode o script antes de migrar, guarde o
.html gerado e, depois de migrar (adicionar os paths novos e remover os
antigos), rode novamente com --compare-with apontando para o .html antigo.
O novo relatorio ganha uma pagina "Validacao de Migracao" comparando, por
host/device: quantidade de LUNs, quantidade de paths e se todos os paths
atuais estao saudaveis (active/standby; dead/disabled sao sinalizados).

Com --cluster all, gera um relatorio separado para cada cluster do vCenter.

Codigos de saida:
    0 = relatorio(s) gerado(s), sem problemas
    1 = erro (configuracao, conexao, cluster nao encontrado, falha de cluster...)
    2 = relatorio(s) gerado(s), mas com divergencia na validacao ou host(s)
        que falharam na coleta

Uso:
    python vmware-paths-validation.py --cluster CLUSTER-EXEMPLO
    python vmware-paths-validation.py --cluster all
    python vmware-paths-validation.py --cluster CLUSTER-EXEMPLO --compare-with reports\\CLUSTER-EXEMPLO_antes.html
"""

from __future__ import annotations

import argparse
import re
import sys
from datetime import datetime
from html import escape
from pathlib import Path

from pyVmomi import vim

import html_report as hrep
import vcenter_config as vconf

ALL_CLUSTERS = "all"  # valor especial de --cluster: um relatorio por cluster do vCenter
HOST_COLLECTION_ERROR = "erro na coleta"  # "Estado de Conexao" de um host cuja coleta falhou

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_ISSUES = 2  # relatorio gerado, mas com divergencia ou host(s) com falha na coleta
HEALTHY_PATH_STATUSES = {"active", "standby"}
VALIDATION_COLUMNS = ["Host", "LUNs Antes", "LUNs Depois", "Paths Antes", "Paths Depois", "Status"]

BASE_DIR = Path(__file__).resolve().parent
REPORTS_DIR = BASE_DIR / "reports"

HOST_CONNECTION_STATE = {
    vim.HostSystem.ConnectionState.connected: "connected",
    vim.HostSystem.ConnectionState.disconnected: "disconnected",
    vim.HostSystem.ConnectionState.notResponding: "notResponding",
}

HOST_POWER_STATE = {
    vim.HostSystem.PowerState.poweredOn: "poweredOn",
    vim.HostSystem.PowerState.poweredOff: "poweredOff",
    vim.HostSystem.PowerState.standBy: "standBy",
    vim.HostSystem.PowerState.unknown: "unknown",
}

HOST_SUMMARY_COLUMNS = [
    "Cluster",
    "Host",
    "LUNs",
    "Paths",
    "Estado de Conexao",
    "Power State",
    "Versao ESXi",
    "Build",
    "Fabricante",
    "Modelo",
]
STORAGE_ADAPTERS_COLUMNS = ["Adapter", "Model", "Type", "Status", "Identifier", "Targets", "Devices", "Paths"]
DEVICES_COLUMNS = ["LUN", "Name", "Capacity", "Datastore", "Operation State"]
PATHS_COLUMNS = ["LUN", "Runtime Name", "Target", "Status", "Device"]
STORAGE_DEVICES_COLUMNS = [
    "LUN",
    "Name",
    "Capacity",
    "Datastore",
    "Operational State",
    "Adapter",
    "Path Selection Policy",
    "Paths",
]
HOST_LUN_PATHS_COLUMNS = ["Device", "Qtd Paths", "Paths", "Status"]

_RUNTIME_NAME_RE = re.compile(r":C\d+:T(\d+):L(\d+)$")


def log(message: str, level: int, debug_level: int) -> None:
    """Imprime a mensagem no console se debug_level configurado permitir."""
    if debug_level >= level:
        timestamp = datetime.now().strftime("%H:%M:%S")
        print(f"[{timestamp}] {message}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Lista todos os hosts ESXi de um cluster do vCenter."
    )
    parser.add_argument(
        "--cluster",
        required=True,
        help=(
            "Nome do cluster no vCenter (obrigatorio). Ex: --cluster CLUSTER-EXEMPLO. "
            f"Use '--cluster {ALL_CLUSTERS}' para gerar um relatorio para cada cluster do vCenter."
        ),
    )
    parser.add_argument(
        "--config",
        default=str(vconf.DEFAULT_CONFIG_FILE),
        help="Caminho para o arquivo de configuracao (default: vmware-paths-validation.conf)",
    )
    parser.add_argument(
        "--compare-with",
        metavar="RELATORIO_ANTERIOR.html",
        help=(
            "Caminho para um relatorio .html gerado anteriormente por este script "
            "(ex: antes de uma migracao de storage). Se informado, adiciona uma pagina "
            "'Validacao de Migracao' comparando a quantidade de LUNs/paths e a saude "
            "dos paths atuais contra esse relatorio anterior."
        ),
    )
    return parser.parse_args()


def find_cluster(content, cluster_name: str):
    view = content.viewManager.CreateContainerView(
        content.rootFolder, [vim.ClusterComputeResource], True
    )
    try:
        for cluster in view.view:
            if cluster.name == cluster_name:
                return cluster
    finally:
        view.Destroy()
    return None


def list_clusters(content) -> list:
    """Retorna todos os clusters do vCenter, ordenados por nome."""
    view = content.viewManager.CreateContainerView(
        content.rootFolder, [vim.ClusterComputeResource], True
    )
    try:
        clusters = list(view.view)
    finally:
        view.Destroy()
    return sorted(clusters, key=lambda cluster: cluster.name)


def list_available_clusters(content) -> list[str]:
    return [cluster.name for cluster in list_clusters(content)]


def collect_host_summary(cluster_name: str, host_name: str, host) -> dict:
    """
    Coleta os dados gerais do host a partir de `host.summary` (uma unica
    chamada ao vCenter). No pyVmomi cada acesso a uma propriedade de um
    managed object (ex: host.config, host.hardware) e uma ida ao vCenter que
    traz o objeto inteiro — host.config e host.hardware sao bem grandes.
    """
    summary = host.summary
    runtime = summary.runtime if summary is not None else None

    connection_state = power_state = "N/A"
    if runtime is not None:
        connection_state = HOST_CONNECTION_STATE.get(runtime.connectionState, str(runtime.connectionState))
        power_state = HOST_POWER_STATE.get(runtime.powerState, str(runtime.powerState))

    version = build = vendor = model = "N/A"
    product = summary.config.product if summary is not None and summary.config is not None else None
    if product is not None:
        version = product.version or "N/A"
        build = product.build or "N/A"
    hardware = summary.hardware if summary is not None else None
    if hardware is not None:
        vendor = hardware.vendor or "N/A"
        model = hardware.model or "N/A"

    return {
        "Cluster": cluster_name,
        "Host": host_name,
        "Estado de Conexao": connection_state,
        "Power State": power_state,
        "Versao ESXi": version,
        "Build": build,
        "Fabricante": vendor,
        "Modelo": model,
    }


def _format_wwn(wwn) -> str:
    if not wwn:
        return "N/A"
    # A API devolve o WWN como xsd:long (64 bits COM sinal): WWNs com o bit
    # mais alto ligado chegam negativos. A mascara converte para sem sinal.
    hex_str = format(int(wwn) & 0xFFFFFFFFFFFFFFFF, "016x")
    return ":".join(hex_str[i : i + 2] for i in range(0, 16, 2))


def _hba_type_label(hba) -> str:
    if isinstance(hba, vim.host.FibreChannelOverEthernetHba):
        return "FCoE"
    if isinstance(hba, vim.host.FibreChannelHba):
        return "Fibre Channel"
    if isinstance(hba, vim.host.InternetScsiHba):
        return "iSCSI Software Adapter" if hba.isSoftwareBased else "iSCSI"
    if isinstance(hba, vim.host.SerialAttachedHba):
        return "SAS"
    if isinstance(hba, vim.host.BlockHba):
        return "Block SCSI"
    if isinstance(hba, vim.host.ParallelScsiHba):
        return "Parallel SCSI"
    if isinstance(hba, vim.host.RdmaHba):
        return "RDMA"
    if isinstance(hba, vim.host.PcieHba):
        return "PCIe"
    if isinstance(hba, vim.host.TcpHba):
        return "TCP/IP"
    return getattr(hba, "driver", None) or type(hba).__name__.rsplit(".", 1)[-1]


def _hba_identifier(hba) -> str:
    if isinstance(hba, vim.host.FibreChannelHba):
        return _format_wwn(hba.portWorldWideName)
    if isinstance(hba, vim.host.InternetScsiHba):
        return hba.iScsiName or "N/A"
    if isinstance(hba, vim.host.SerialAttachedHba):
        return hba.nodeWorldWideName or "N/A"
    return "N/A"


def _path_target_identifier(transport) -> str:
    if transport is None:
        return "N/A"
    if isinstance(transport, vim.host.FibreChannelTargetTransport):
        return _format_wwn(transport.portWorldWideName)
    if isinstance(transport, vim.host.InternetScsiTargetTransport):
        return transport.iScsiName or "N/A"
    return "N/A"


def _format_capacity(scsi_lun) -> str:
    if isinstance(scsi_lun, vim.host.ScsiDisk) and scsi_lun.capacity:
        total_bytes = scsi_lun.capacity.block * scsi_lun.capacity.blockSize
        return f"{total_bytes / (1024 ** 3):.2f} GB"
    return "N/A"


def _datastore_extents(datastore, cache: dict | None) -> tuple[str, list[str]] | None:
    """
    Retorna (nome do datastore, diskNames dos extents VMFS) ou None se o
    datastore nao for VMFS/nao puder ser lido. Usa `cache` (por moId) para nao
    reconsultar `datastore.info` de datastores compartilhados entre os hosts
    do cluster (cada acesso e uma ida ao vCenter).
    """
    key = getattr(datastore, "_moId", None)
    if cache is not None and key is not None and key in cache:
        return cache[key]

    result = None
    try:
        info = datastore.info
    except Exception:
        info = None
    vmfs = getattr(info, "vmfs", None) if info is not None else None
    if vmfs and vmfs.extent:
        name = getattr(info, "name", None) or "N/A"
        result = (name, [extent.diskName for extent in vmfs.extent])

    if cache is not None and key is not None:
        cache[key] = result
    return result


def _build_datastore_by_diskname(host, datastore_cache: dict | None = None) -> dict[str, str]:
    """Mapeia canonicalName de um device -> nome(s) de datastore VMFS que o utilizam como extent."""
    mapping: dict[str, set[str]] = {}
    for datastore in host.datastore or []:
        extents = _datastore_extents(datastore, datastore_cache)
        if extents is None:
            continue
        name, disk_names = extents
        for disk_name in disk_names:
            mapping.setdefault(disk_name, set()).add(name)
    return {disk_name: ", ".join(sorted(names)) for disk_name, names in mapping.items()}


def _describe_scsi_lun(scsi_lun, fallback_key: str | None, datastore_by_diskname: dict) -> dict:
    """
    Campos comuns de exibicao de um device (ScsiLun), usados tanto na visao
    por adapter quanto na visao Storage Devices. `fallback_key` e usado como
    canonicalName quando a key nao pode ser resolvida para um ScsiLun.
    """
    canonical_name = scsi_lun.canonicalName if scsi_lun else (fallback_key or "N/A")
    display_name = (scsi_lun.displayName if scsi_lun and scsi_lun.displayName else canonical_name) or "N/A"
    return {
        "canonical_name": canonical_name,
        "name": display_name,
        "capacity": _format_capacity(scsi_lun) if scsi_lun else "N/A",
        "datastore": datastore_by_diskname.get(canonical_name, "N/A"),
        "operational_state": (
            ", ".join(scsi_lun.operationalState) if scsi_lun and scsi_lun.operationalState else "N/A"
        ),
    }


def _path_status(path, default: str) -> str:
    """Estado do path: prefere `state` (pathState esta obsoleto desde o vSphere 4.0)."""
    return getattr(path, "state", None) or getattr(path, "pathState", None) or default


def _lun_sort_key(lun, name) -> tuple:
    """Ordena por numero de LUN (numericamente: 2 antes de 10); LUNs sem numero ('N/A') vao para o fim."""
    if isinstance(lun, int):
        return (0, lun, str(name))
    if isinstance(lun, str) and lun.isdigit():
        return (0, int(lun), str(name))
    return (1, 0, str(name))


def collect_adapter_devices(interface, scsi_lun_by_key: dict, datastore_by_diskname: dict) -> list[dict]:
    """Lista os devices (LUNs) unicos visiveis atraves de um adaptador (via topologia SCSI)."""
    rows = []
    seen_keys = set()
    for target in (interface.target if interface else []) or []:
        for topo_lun in target.lun or []:
            if topo_lun.scsiLun is None:
                continue
            lun_key = str(topo_lun.scsiLun)
            if lun_key in seen_keys:
                continue
            seen_keys.add(lun_key)

            info = _describe_scsi_lun(scsi_lun_by_key.get(lun_key), lun_key, datastore_by_diskname)
            rows.append(
                {
                    "LUN": topo_lun.lun,
                    "Name": info["name"],
                    "Capacity": info["capacity"],
                    "Datastore": info["datastore"],
                    "Operation State": info["operational_state"],
                }
            )

    rows.sort(key=lambda r: _lun_sort_key(r["LUN"], r["Name"]))
    return rows


def collect_adapter_paths(hba, storage, scsi_lun_by_key: dict) -> list[dict]:
    """Lista os caminhos (paths) de multipathing que passam por um adaptador especifico."""
    rows = []
    if not storage.multipathInfo or not storage.multipathInfo.lun:
        return rows

    for logical_unit in storage.multipathInfo.lun:
        device_key = str(logical_unit.lun) if logical_unit.lun is not None else None
        scsi_lun = scsi_lun_by_key.get(device_key) if device_key else None
        device_name = scsi_lun.canonicalName if scsi_lun else (device_key or "N/A")

        for path in logical_unit.path or []:
            if str(path.adapter) != hba.key:
                continue

            match = _RUNTIME_NAME_RE.search(path.name or "")
            lun_number = match.group(2) if match else "N/A"

            target_id = _path_target_identifier(path.transport)
            if target_id == "N/A" and match:
                target_id = f"T{match.group(1)}"

            status = _path_status(path, "N/A")

            rows.append(
                {
                    "LUN": lun_number,
                    "Runtime Name": path.name,
                    "Target": target_id,
                    "Status": status,
                    "Device": device_name,
                }
            )

    rows.sort(key=lambda r: r["Runtime Name"] or "")
    return rows


def collect_host_storage_adapters(storage, datastore_by_diskname: dict) -> list[dict]:
    """
    Coleta os adaptadores de armazenamento (HBAs) de um host a partir do seu
    `host.config.storageDevice` (lido uma unica vez pelo chamador). Retorna uma
    lista de registros, cada um com:
      - "summary": dict com as colunas exibidas na pagina "Storage Adapters"
      - "devices": lista de devices visiveis atraves do adaptador
      - "paths": lista de paths de multipathing atraves do adaptador

    Campos marcados como "link" na API do vCenter (ex: ScsiTopology.Interface.adapter,
    ScsiTopology.Lun.scsiLun, MultipathInfo.LogicalUnit.lun) nao trazem o
    objeto completo: vem como um 'Link' (subclasse de str) contendo apenas a
    'key' do objeto referenciado, que precisa ser resolvida contra a lista
    completa (hostBusAdapter/scsiLun).
    """
    if storage is None or not storage.hostBusAdapter:
        return []

    scsi_lun_by_key = {lun.key: lun for lun in (storage.scsiLun or [])}

    topology_by_key = {}
    if storage.scsiTopology and storage.scsiTopology.adapter:
        for interface in storage.scsiTopology.adapter:
            if interface.adapter is not None:
                topology_by_key[str(interface.adapter)] = interface

    records = []
    for hba in storage.hostBusAdapter:
        interface = topology_by_key.get(hba.key)
        targets = interface.target if (interface and interface.target) else []

        device_rows = collect_adapter_devices(interface, scsi_lun_by_key, datastore_by_diskname)
        path_rows = collect_adapter_paths(hba, storage, scsi_lun_by_key)

        summary = {
            "Adapter": hba.device,
            "Model": hba.model or "N/A",
            "Type": _hba_type_label(hba),
            "Status": hba.status or "N/A",
            "Identifier": _hba_identifier(hba),
            "Targets": len(targets),
            "Devices": len(device_rows),
            "Paths": len(path_rows),
        }
        records.append({"summary": summary, "devices": device_rows, "paths": path_rows})

    records.sort(key=lambda r: r["summary"]["Adapter"])
    return records


def _build_lun_number_by_device_key(storage) -> dict[str, int]:
    """Mapeia a key (link) de um ScsiLun -> numero de LUN, a partir da topologia SCSI."""
    mapping: dict[str, int] = {}
    if storage.scsiTopology and storage.scsiTopology.adapter:
        for interface in storage.scsiTopology.adapter:
            for target in interface.target or []:
                for topo_lun in target.lun or []:
                    if topo_lun.scsiLun is None:
                        continue
                    mapping.setdefault(str(topo_lun.scsiLun), topo_lun.lun)
    return mapping


def collect_host_storage_devices(storage, datastore_by_diskname: dict) -> list[dict]:
    """
    Coleta os devices (LUNs) de um host, um registro por device, agregando
    os adaptadores que o enxergam e a quantidade total de paths (baseado em
    storageDevice.multipathInfo). `storage` e o `host.config.storageDevice`
    lido uma unica vez pelo chamador.
    """
    if storage is None or not storage.multipathInfo or not storage.multipathInfo.lun:
        return []

    scsi_lun_by_key = {lun.key: lun for lun in (storage.scsiLun or [])}
    adapter_device_by_key = {hba.key: hba.device for hba in (storage.hostBusAdapter or [])}
    lun_number_by_device_key = _build_lun_number_by_device_key(storage)

    rows = []
    for logical_unit in storage.multipathInfo.lun:
        device_key = str(logical_unit.lun) if logical_unit.lun is not None else None
        scsi_lun = scsi_lun_by_key.get(device_key) if device_key else None
        info = _describe_scsi_lun(scsi_lun, device_key, datastore_by_diskname)

        paths = logical_unit.path or []
        adapters = sorted(
            {adapter_device_by_key.get(str(path.adapter), str(path.adapter)) for path in paths if path.adapter}
        )

        lun_number = lun_number_by_device_key.get(device_key, "N/A")
        if lun_number == "N/A" and paths:
            match = _RUNTIME_NAME_RE.search(paths[0].name or "")
            if match:
                lun_number = int(match.group(2))

        policy = logical_unit.policy.policy if logical_unit.policy else "N/A"
        path_statuses = [_path_status(path, "unknown") for path in paths]
        path_names = [path.name for path in paths if path.name]

        rows.append(
            {
                "LUN": lun_number,
                "Name": info["name"],
                "Capacity": info["capacity"],
                "Datastore": info["datastore"],
                "Operational State": info["operational_state"],
                "Adapter": ", ".join(adapters) if adapters else "N/A",
                "Path Selection Policy": policy,
                "Paths": len(paths),
                # Campos internos (nao aparecem nas colunas da tabela) usados para
                # comparacao de baseline via --compare-with e para a pagina de
                # Resumo do Host (Device x Paths).
                "_canonical_name": info["canonical_name"],
                "_path_statuses": path_statuses,
                "_path_names": path_names,
            }
        )

    rows.sort(key=lambda r: _lun_sort_key(r["LUN"], r["Name"]))
    return rows


def _normalize_device_rows(rows: list[dict]) -> list[dict]:
    """
    Converte as linhas retornadas por collect_host_storage_devices (colunas
    de exibicao + campos internos "_canonical_name"/"_path_statuses") para o
    formato normalizado usado tanto no payload embutido no HTML quanto na
    comparacao (compare_host_devices).
    """
    return [
        {
            "canonical_name": row["_canonical_name"],
            "name": row["Name"],
            "lun": row["LUN"],
            "paths": row["Paths"],
            "path_statuses": row["_path_statuses"],
            "path_names": row["_path_names"],
            "datastore": row["Datastore"],
            "adapter": row["Adapter"],
        }
        for row in rows
    ]


def build_raw_data(cluster_name: str, generated_at: str, device_rows_by_host: dict[str, list[dict]]) -> dict:
    """
    Monta o payload que sera embutido no HTML gerado (ver html_report.SiteBuilder.set_raw_data),
    usado depois como baseline por --compare-with.
    """
    hosts_payload = {
        host_name: _normalize_device_rows(rows) for host_name, rows in device_rows_by_host.items()
    }
    return {"cluster": cluster_name, "generated_at": generated_at, "hosts": hosts_payload}


def compare_host_devices(old_devices: list[dict], new_devices: list[dict]) -> dict:
    """
    Compara os devices de um host entre dois momentos (baseline "antes" x
    coleta atual "depois"), identificando: LUNs que sumiram/apareceram,
    mudancas na quantidade de paths (com os Runtime Names especificos
    adicionados/removidos, quando disponiveis), devices com o mesmo total
    de paths mas com paths diferentes ("path_swaps") e paths que nao estao
    saudaveis (fora de HEALTHY_PATH_STATUSES) na coleta atual.

    Ambas as listas devem estar no formato normalizado (ver _normalize_device_rows).
    """
    old_by_key = {d["canonical_name"]: d for d in old_devices}
    new_by_key = {d["canonical_name"]: d for d in new_devices}

    missing_devices = sorted(set(old_by_key) - set(new_by_key))
    new_devices_found = sorted(set(new_by_key) - set(old_by_key))

    path_count_changes = []
    path_swaps = []
    for key in sorted(set(old_by_key) & set(new_by_key)):
        old_dev, new_dev = old_by_key[key], new_by_key[key]
        before, after = old_dev["paths"], new_dev["paths"]

        # Runtime Names especificos adicionados/removidos (so calculavel se
        # ambos os lados tiverem "path_names" no payload embutido; baselines
        # gerados por versoes antigas do script podem nao ter esse campo).
        added = removed = None
        if "path_names" in old_dev and "path_names" in new_dev:
            old_names, new_names = set(old_dev["path_names"]), set(new_dev["path_names"])
            added = sorted(new_names - old_names)
            removed = sorted(old_names - new_names)

        if before != after:
            path_count_changes.append(
                {"canonical_name": key, "before": before, "after": after, "added": added, "removed": removed}
            )
        elif added or removed:
            # Mesma quantidade de paths, mas a composicao mudou (ex: um path
            # antigo foi removido e um novo assumiu o lugar).
            path_swaps.append({"canonical_name": key, "added": added, "removed": removed})

    unhealthy_paths = []
    for key in sorted(new_by_key):
        statuses = new_by_key[key].get("path_statuses") or []
        bad = [s for s in statuses if s.strip().lower() not in HEALTHY_PATH_STATUSES]
        if bad:
            unhealthy_paths.append({"canonical_name": key, "statuses": bad})

    lun_count_before, lun_count_after = len(old_devices), len(new_devices)
    path_count_before = sum(d["paths"] for d in old_devices)
    path_count_after = sum(d["paths"] for d in new_devices)

    # Criterios criticos. A quantidade total de LUNs NAO entra aqui: LUNs que
    # sumiram ja sao pegas por missing_devices, e LUNs novas sao informativas
    # (comum numa troca de SAN, em que as LUNs novas ganham canonicalNames novos).
    ok = (
        not missing_devices
        and not any(change["after"] < change["before"] for change in path_count_changes)
        and not unhealthy_paths
    )

    return {
        "lun_count_before": lun_count_before,
        "lun_count_after": lun_count_after,
        "path_count_before": path_count_before,
        "path_count_after": path_count_after,
        "missing_devices": missing_devices,
        "new_devices": new_devices_found,
        "path_count_changes": path_count_changes,
        "path_swaps": path_swaps,
        "unhealthy_paths": unhealthy_paths,
        "ok": ok,
    }


def _validation_status_label(comparison: dict) -> str:
    """
    Status exibido por host na tabela-resumo da Validacao de Migracao:
      - "Divergencia": algum criterio critico falhou (ver compare_host_devices.ok).
      - "Atencao": sem criticos, mas ao menos um device teve a composicao dos
        paths alterada mantendo a mesma quantidade total (path_swaps) — ex: um
        path antigo foi removido e um novo assumiu o lugar.
      - "OK": nenhuma alteracao relevante detectada.
    """
    if not comparison["ok"]:
        return "Divergencia"
    if comparison.get("path_swaps"):
        return "Atencao"
    return "OK"


def _has_details(comparison: dict) -> bool:
    """True se o host tem algo a detalhar (critico ou informativo) na pagina de validacao."""
    return bool(
        not comparison["ok"]
        or comparison.get("path_swaps")
        or comparison["new_devices"]
        or comparison["path_count_changes"]
    )


def _escape_join(values) -> str:
    """Junta valores (vindos do vCenter/baseline) com ', ' escapando cada um para HTML."""
    return ", ".join(escape(str(value)) for value in values)


def _format_path_count_change(change: dict) -> str:
    """Formata (em HTML) uma linha de mudanca de quantidade de paths, incluindo os Runtime Names quando disponiveis."""
    text = f"{escape(change['canonical_name'])}: {change['before']} &rarr; {change['after']}"
    extras = []
    if change.get("removed"):
        extras.append("removido(s): " + _escape_join(change["removed"]))
    if change.get("added"):
        extras.append("novo(s): " + _escape_join(change["added"]))
    if extras:
        text += " (" + "; ".join(extras) + ")"
    return text


def _format_path_swap(swap: dict) -> str:
    """Formata (em HTML) uma linha de troca de paths (mesma quantidade, composicao diferente)."""
    parts = [f"{escape(swap['canonical_name'])}:"]
    if swap.get("removed"):
        parts.append("removido(s) " + _escape_join(swap["removed"]))
    if swap.get("added"):
        parts.append("novo(s) " + _escape_join(swap["added"]))
    return " ".join(parts)


def build_validation_content(
    comparison_by_host: dict[str, dict],
    hosts_only_before: list[str],
    hosts_only_after: list[str],
    failed_hosts: dict[str, str] | None = None,
) -> str:
    """Monta o HTML da pagina 'Validacao de Migracao' a partir das comparacoes por host."""
    summary_rows = [
        {
            "Host": host_name,
            "LUNs Antes": comparison["lun_count_before"],
            "LUNs Depois": comparison["lun_count_after"],
            "Paths Antes": comparison["path_count_before"],
            "Paths Depois": comparison["path_count_after"],
            "Status": _validation_status_label(comparison),
        }
        for host_name, comparison in sorted(comparison_by_host.items())
    ]
    labels = [row["Status"] for row in summary_rows]
    count_ok, count_warn, count_bad = labels.count("OK"), labels.count("Atencao"), labels.count("Divergencia")

    parts = [
        hrep.render_stat_cards(
            [
                {"label": "Hosts comparados", "value": len(summary_rows), "icon": "server"},
                {"label": "OK", "value": count_ok, "icon": "check", "tone": "ok"},
                {"label": "Atencao", "value": count_warn, "icon": "alert", "tone": "warn" if count_warn else "neutral"},
                {"label": "Divergencia", "value": count_bad, "icon": "x", "tone": "bad" if count_bad else "neutral"},
            ]
        ),
        hrep.render_table(VALIDATION_COLUMNS, summary_rows, badge_column="Status"),
    ]

    if failed_hosts:
        parts.append(
            "<h2>Hosts nao validados (falha na coleta)</h2>"
            '<div class="note">'
            + "<br>".join(f"{escape(name)}: {escape(error)}" for name, error in sorted(failed_hosts.items()))
            + "</div>"
        )
    if hosts_only_before:
        parts.append(
            "<h2>Hosts presentes apenas no relatorio anterior</h2>"
            f'<div class="note">{_escape_join(hosts_only_before)}</div>'
        )
    if hosts_only_after:
        parts.append(
            "<h2>Hosts novos (nao existiam no relatorio anterior)</h2>"
            f'<div class="note">{_escape_join(hosts_only_after)}</div>'
        )

    for host_name, comparison in sorted(comparison_by_host.items()):
        # Hosts sem divergencia, mas com alteracoes informativas (devices
        # novos, mais paths), tambem ganham a secao de detalhes.
        if not _has_details(comparison):
            continue
        details = [
            f"<h2>Detalhes: {escape(host_name)} {hrep.badge(_validation_status_label(comparison))}</h2>"
        ]
        if comparison["missing_devices"]:
            details.append(
                "<p><strong>Devices que sumiram (existiam antes, nao encontrados agora):</strong><br>"
                f"{_escape_join(comparison['missing_devices'])}</p>"
            )
        if comparison["new_devices"]:
            details.append(
                "<p><strong>Devices novos (nao existiam no relatorio anterior, informativo):</strong><br>"
                f"{_escape_join(comparison['new_devices'])}</p>"
            )
        shrunk = [c for c in comparison["path_count_changes"] if c["after"] < c["before"]]
        grown = [c for c in comparison["path_count_changes"] if c["after"] > c["before"]]
        if shrunk:
            details.append(
                "<p><strong>Devices com MENOS paths do que antes:</strong><br>"
                + "<br>".join(_format_path_count_change(c) for c in shrunk)
                + "</p>"
            )
        if grown:
            details.append(
                "<p><strong>Devices com MAIS paths do que antes (informativo):</strong><br>"
                + "<br>".join(_format_path_count_change(c) for c in grown)
                + "</p>"
            )
        if comparison.get("path_swaps"):
            details.append(
                "<p><strong>Devices com paths alterados (mesma quantidade de paths, composicao diferente):</strong><br>"
                + "<br>".join(_format_path_swap(s) for s in comparison["path_swaps"])
                + "</p>"
            )
        if comparison["unhealthy_paths"]:
            details.append(
                "<p><strong>Devices com paths nao saudaveis (fora de active/standby):</strong><br>"
                + "<br>".join(
                    f"{escape(d['canonical_name'])}: {_escape_join(d['statuses'])}"
                    for d in comparison["unhealthy_paths"]
                )
                + "</p>"
            )
        parts.append(details[0] + '<div class="note">' + "".join(details[1:]) + "</div>")

    return "\n".join(parts)


def add_validation_page(
    builder: hrep.SiteBuilder,
    comparison_by_host: dict[str, dict],
    hosts_only_before: list[str],
    hosts_only_after: list[str],
    generated_at: str,
    failed_hosts: dict[str, str] | None = None,
) -> None:
    content_html = build_validation_content(comparison_by_host, hosts_only_before, hosts_only_after, failed_hosts)
    total_ok = sum(1 for c in comparison_by_host.values() if c["ok"])
    total_hosts = len(comparison_by_host)
    builder.add_validation_page(
        heading="Validacao de Migracao",
        subtitle=f"{total_ok} de {total_hosts} host(s) sem divergencias",
        content_html=content_html,
    )


def add_index_page(
    builder: hrep.SiteBuilder,
    summary_rows: list[dict],
    generated_at: str,
    device_rows_by_host: dict[str, list[dict]] | None = None,
) -> None:
    connected = sum(1 for row in summary_rows if row.get("Estado de Conexao") == "connected")
    total_hosts = len(summary_rows)
    # LUNs unicas no cluster (uma LUN compartilhada por varios hosts conta uma vez).
    unique_luns = len(
        {row["_canonical_name"] for rows in (device_rows_by_host or {}).values() for row in rows}
    )
    cards_html = hrep.render_stat_cards(
        [
            {"label": "Hosts", "value": total_hosts, "icon": "server"},
            {
                "label": "Conectados",
                "value": f"{connected}/{total_hosts}",
                "icon": "plug",
                "tone": "ok" if connected == total_hosts else "warn",
            },
            {"label": "LUNs unicas", "value": unique_luns, "icon": "database", "tone": "info"},
            {"label": "Paths", "value": sum(row.get("Paths", 0) for row in summary_rows), "icon": "route", "tone": "info"},
        ]
    )
    content_html = cards_html + hrep.render_table(
        HOST_SUMMARY_COLUMNS, summary_rows, badge_column="Estado de Conexao"
    )
    builder.set_index_page(
        heading=f"Hosts do cluster: {builder.cluster_name}",
        subtitle=f"Total de hosts: {total_hosts}",
        content_html=content_html,
    )


def _diff_paths_cell(current_paths: list[str], old_paths: list[str] | None) -> hrep.RawHTML | str:
    """
    Monta o conteudo da celula "Paths" da tabela LUNs e Paths. Se `old_paths`
    for informado (modo --compare-with), destaca em verde os paths novos
    (presentes agora, ausentes no relatorio anterior) e em vermelho os paths
    removidos (presentes no relatorio anterior, ausentes agora).
    """
    if old_paths is None:
        return ", ".join(current_paths) if current_paths else "N/A"

    old_set = set(old_paths)
    current_set = set(current_paths)
    removed = [p for p in old_paths if p not in current_set]

    parts = []
    for path_name in current_paths:
        if path_name in old_set:
            parts.append(escape(path_name))
        else:
            parts.append(f'<span class="diff-added">{escape(path_name)}</span>')
    for path_name in removed:
        parts.append(f'<span class="diff-removed">{escape(path_name)}</span>')

    return hrep.RawHTML(", ".join(parts)) if parts else "N/A"


def _lun_change_label(old_device: dict | None, current_paths: list[str]) -> str:
    """
    Rotulo da coluna 'Alteracao' de uma LUN que ainda existe na coleta atual:
      - "Novo": LUN nao existia no relatorio anterior.
      - "N/A": relatorio anterior nao tem "path_names" (baseline de versao antiga do script).
      - "Alterado": o conjunto de Runtime Names mudou (mesma LUN, paths diferentes).
      - "Sem alteracao": os Runtime Names sao exatamente os mesmos de antes.
    """
    if old_device is None:
        return "Novo"
    old_paths = old_device.get("path_names")
    if old_paths is None:
        return "N/A"
    return "Sem alteracao" if set(old_paths) == set(current_paths) else "Alterado"


def build_lun_paths_rows(device_rows: list[dict], old_devices_by_canonical: dict[str, dict] | None = None) -> list[dict]:
    """
    Monta as linhas Device x Paths (quantidade + Runtime Name de cada path) para
    a pagina 'Resumo do Host'. Se `old_devices_by_canonical` for informado
    (modo --compare-with):
      - Colore os paths novos (verde) e removidos (vermelho) na celula "Paths".
      - Adiciona a coluna "Alteracao" (Novo/Alterado/Sem alteracao) por LUN.
      - Inclui, ao final, uma linha para cada LUN que existia no relatorio
        anterior mas nao foi encontrada na coleta atual (badge "Removida",
        com todos os paths antigos marcados em vermelho).
    """
    rows = []
    current_canonical_names = set()
    for row in device_rows:
        current_canonical_names.add(row["_canonical_name"])

        old_device = None
        old_paths = None
        if old_devices_by_canonical is not None:
            old_device = old_devices_by_canonical.get(row["_canonical_name"])
            if old_device is None:
                # Device novo (nao existia no relatorio anterior): todos os
                # paths atuais sao, de fato, novos.
                old_paths = []
            elif "path_names" in old_device:
                old_paths = old_device["path_names"]
            else:
                # Relatorio anterior nao tem esse dado (gerado por uma versao
                # antiga do script, antes do campo "path_names" existir no
                # payload embutido). Nao ha como comparar com seguranca, entao
                # nao colore nada (old_paths permanece None).
                old_paths = None

        record = {
            "Device": row["Name"],
            "Qtd Paths": row["Paths"],
            "Paths": _diff_paths_cell(row["_path_names"], old_paths),
            "Status": ", ".join(row["_path_statuses"]) if row["_path_statuses"] else "N/A",
        }
        if old_devices_by_canonical is not None:
            record["Alteracao"] = _lun_change_label(old_device, row["_path_names"])
        rows.append(record)

    if old_devices_by_canonical is not None:
        removed_keys = sorted(set(old_devices_by_canonical) - current_canonical_names)
        for canonical_name in removed_keys:
            old_device = old_devices_by_canonical[canonical_name]
            old_paths = old_device.get("path_names") or []
            rows.append(
                {
                    "Device": old_device.get("name", canonical_name),
                    "Qtd Paths": 0,
                    "Paths": _diff_paths_cell([], old_paths) if old_paths else "N/A",
                    "Status": "N/A",
                    "Alteracao": "Removida",
                }
            )
    return rows


def add_host_summary_page(
    builder: hrep.SiteBuilder,
    device_rows: list[dict],
    host_name: str,
    generated_at: str,
    old_devices_by_canonical: dict[str, dict] | None = None,
) -> None:
    unhealthy = sum(
        1
        for row in device_rows
        for status in row["_path_statuses"]
        if status.strip().lower() not in HEALTHY_PATH_STATUSES
    )
    totals_html = hrep.render_stat_cards(
        [
            {"label": "LUNs", "value": len(device_rows), "icon": "database"},
            {"label": "Paths", "value": sum(row["Paths"] for row in device_rows), "icon": "route", "tone": "info"},
            {
                "label": "Paths nao saudaveis",
                "value": unhealthy,
                "icon": "alert" if unhealthy else "check",
                "tone": "bad" if unhealthy else "ok",
            },
        ]
    )

    comparing = old_devices_by_canonical is not None
    lun_paths_columns = HOST_LUN_PATHS_COLUMNS + ["Alteracao"] if comparing else HOST_LUN_PATHS_COLUMNS
    lun_paths_html = hrep.render_table(
        lun_paths_columns,
        build_lun_paths_rows(device_rows, old_devices_by_canonical),
        badge_columns=["Status", "Alteracao"] if comparing else ["Status"],
        empty_message="Nenhuma LUN encontrada neste host.",
    )
    legend_html = ""
    if comparing:
        legend_html = (
            '<p class="diff-legend">Comparando com o relatorio anterior — '
            '<span class="diff-added">verde</span> = path novo, '
            '<span class="diff-removed">vermelho</span> = path removido. '
            "Linhas marcadas como <strong>Removida</strong> sao LUNs que existiam no relatorio "
            "anterior e nao foram encontradas na coleta atual.</p>"
        )
    builder.add_host_summary_page(
        host_name,
        heading=f"Resumo do Host: {host_name}",
        subtitle="Totais do host e paths de cada LUN",
        content_html=f"{totals_html}\n<h2>LUNs e Paths</h2>\n{legend_html}{lun_paths_html}",
    )


def add_storage_adapters_page(
    builder: hrep.SiteBuilder, adapter_summaries: list[dict], host_name: str, generated_at: str
) -> None:
    content_html = hrep.render_table(
        STORAGE_ADAPTERS_COLUMNS,
        adapter_summaries,
        badge_column="Status",
        empty_message="Nenhum adaptador de armazenamento encontrado neste host.",
    )
    builder.add_storage_adapters_page(
        host_name,
        heading=f"Storage Adapters: {host_name}",
        subtitle=f"Total de adaptadores: {len(adapter_summaries)}",
        content_html=content_html,
    )


def add_storage_devices_page(
    builder: hrep.SiteBuilder, device_rows: list[dict], host_name: str, generated_at: str
) -> None:
    content_html = hrep.render_table(
        STORAGE_DEVICES_COLUMNS,
        device_rows,
        badge_column="Operational State",
        empty_message="Nenhum device de armazenamento encontrado neste host.",
    )
    builder.add_storage_devices_page(
        host_name,
        heading=f"Storage Devices: {host_name}",
        subtitle=f"Total de devices: {len(device_rows)}",
        content_html=content_html,
    )


def add_adapter_detail_page(builder: hrep.SiteBuilder, record: dict, host_name: str, generated_at: str) -> None:
    adapter_name = record["summary"]["Adapter"]
    devices_html = hrep.render_table(
        DEVICES_COLUMNS,
        record["devices"],
        badge_column="Operation State",
        empty_message="Nenhum device encontrado para este adaptador.",
    )
    paths_html = hrep.render_table(
        PATHS_COLUMNS,
        record["paths"],
        badge_column="Status",
        empty_message="Nenhum path encontrado para este adaptador.",
    )
    content_html = f"""
    <h2>Devices</h2>
    {devices_html}
    <h2>Paths</h2>
    {paths_html}
    """
    builder.add_adapter_detail_page(
        host_name,
        adapter_name,
        heading=f"Adapter: {adapter_name} ({host_name})",
        subtitle=(
            f"Devices: {len(record['devices'])} &mdash; Paths: {len(record['paths'])}"
        ),
        content_html=content_html,
    )


def load_baseline(compare_path: Path, debug_level: int) -> tuple[str | None, dict[str, list[dict]]] | None:
    """
    Le o relatorio anterior informado em --compare-with e retorna
    (nome do cluster do baseline, devices por host do payload embutido):
      - None se o arquivo nao existir/nao puder ser lido (erro fatal);
      - (None, {}) se o arquivo nao tiver o payload (versao antiga do script):
        a comparacao e ignorada com um aviso.
    Chamado ANTES de conectar ao vCenter, para nao coletar o cluster inteiro
    so para descobrir no fim que o caminho do baseline esta errado.
    """
    if not compare_path.is_file():
        print(f"Arquivo para comparacao nao encontrado: {compare_path}", file=sys.stderr)
        return None
    try:
        html_text = compare_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        print(f"Falha ao ler o arquivo para comparacao '{compare_path}': {exc}", file=sys.stderr)
        return None

    old_data = hrep.extract_embedded_data(html_text)
    if old_data is None:
        print(
            f"O arquivo '{compare_path}' nao contem dados de baseline "
            "(foi gerado por uma versao antiga do script?). A comparacao sera ignorada.",
            file=sys.stderr,
        )
        return None, {}

    log(
        f"Baseline para comparacao: '{compare_path}' "
        f"(gerado em {old_data.get('generated_at', '?')}).",
        1,
        debug_level,
    )
    old_hosts = old_data.get("hosts", {}) or {}
    if old_hosts and not any("path_names" in d for devices in old_hosts.values() for d in devices):
        print(
            f"Aviso: '{compare_path}' foi gerado por uma versao do script anterior ao campo "
            "'path_names'. A coloracao de paths novos/removidos na pagina 'Resumo do Host' "
            "sera ignorada (as demais comparacoes continuam normalmente).",
            file=sys.stderr,
        )
    return old_data.get("cluster"), old_hosts


def collect_cluster(cluster, cluster_name: str, datastore_cache: dict, debug_level: int) -> dict:
    """
    Coleta resumo, storage adapters e storage devices de todos os hosts de um
    cluster. Uma falha na coleta de um host nao derruba o cluster: o host
    entra no relatorio com o estado HOST_COLLECTION_ERROR, sem devices, e e
    listado em "failed_hosts" (host -> mensagem de erro).
    """
    log(f"Cluster '{cluster_name}': coletando hosts, storage adapters e storage devices...", 1, debug_level)
    summary_rows = []
    adapter_records_by_host: dict[str, list[dict]] = {}
    device_rows_by_host: dict[str, list[dict]] = {}
    failed_hosts: dict[str, str] = {}
    for esxi_host in cluster.host:
        # Cada acesso a uma propriedade de managed object no pyVmomi e uma
        # chamada ao vCenter: le nome e config (que e grande) uma vez so.
        try:
            host_name = esxi_host.name
        except Exception:
            host_name = str(getattr(esxi_host, "_moId", None) or "host-desconhecido")
        log(f"Coletando dados do host {host_name}...", 2, debug_level)
        try:
            summary_row = collect_host_summary(cluster_name, host_name, esxi_host)

            host_config = esxi_host.config
            storage = host_config.storageDevice if host_config is not None else None
            datastore_by_diskname = (
                _build_datastore_by_diskname(esxi_host, datastore_cache) if storage is not None else {}
            )

            adapter_records = collect_host_storage_adapters(storage, datastore_by_diskname)
            device_rows = collect_host_storage_devices(storage, datastore_by_diskname)
        except Exception as exc:
            error = str(exc) or type(exc).__name__
            print(f"Aviso: falha ao coletar o host '{host_name}' do cluster '{cluster_name}': {error}", file=sys.stderr)
            failed_hosts[host_name] = error
            summary_row = {column: "N/A" for column in HOST_SUMMARY_COLUMNS}
            summary_row.update({"Cluster": cluster_name, "Host": host_name, "Estado de Conexao": HOST_COLLECTION_ERROR})
            adapter_records, device_rows = [], []

        adapter_records_by_host[host_name] = adapter_records
        device_rows_by_host[host_name] = device_rows
        summary_row["LUNs"] = len(device_rows)
        summary_row["Paths"] = sum(row["Paths"] for row in device_rows)
        summary_rows.append(summary_row)

    log(f"{len(summary_rows)} host(s) encontrado(s) no cluster '{cluster_name}'.", 1, debug_level)
    for row in summary_rows:
        adapter_count = len(adapter_records_by_host[row["Host"]])
        device_count = len(device_rows_by_host[row["Host"]])
        log(
            f"  - {row['Host']} ({row['Estado de Conexao']}, {row['Power State']}, "
            f"{adapter_count} storage adapter(s), {device_count} storage device(s))",
            2,
            debug_level,
        )

    return {
        "cluster_name": cluster_name,
        "summary_rows": summary_rows,
        "adapter_records_by_host": adapter_records_by_host,
        "device_rows_by_host": device_rows_by_host,
        "failed_hosts": failed_hosts,
    }


def _safe_filename(name: str) -> str:
    """Remove caracteres invalidos em nomes de arquivo no Windows."""
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .") or "cluster"


def _unique_report_path(cluster_name: str) -> Path:
    """Caminho do relatorio em reports/; acrescenta _2, _3... se ja existir um no mesmo segundo."""
    REPORTS_DIR.mkdir(exist_ok=True)
    stem = f"{_safe_filename(cluster_name)}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    output_path = REPORTS_DIR / f"{stem}.html"
    suffix = 2
    while output_path.exists():
        output_path = REPORTS_DIR / f"{stem}_{suffix}.html"
        suffix += 1
    return output_path


def write_cluster_report(
    data: dict, old_hosts: dict[str, list[dict]], debug_level: int, vcenter_host: str | None = None
) -> dict:
    """
    Monta o relatorio HTML de um cluster (dados de collect_cluster) e grava em
    reports/. Retorna {"path": Path, "divergent_hosts": [...], "failed_hosts": {...}}.
    """
    cluster_name = data["cluster_name"]
    summary_rows = data["summary_rows"]
    adapter_records_by_host = data["adapter_records_by_host"]
    device_rows_by_host = data["device_rows_by_host"]
    failed_hosts = data.get("failed_hosts") or {}

    host_names = [row["Host"] for row in summary_rows]
    adapters_by_host = {
        host_name: [record["summary"]["Adapter"] for record in adapter_records_by_host[host_name]]
        for host_name in host_names
    }

    generated_at = datetime.now().strftime("%d/%m/%Y %H:%M:%S")

    # old_hosts (--compare-with) ja foi lido antes da conexao, para que a
    # pagina "Resumo do Host" possa colorir os paths novos/removidos.
    builder = hrep.SiteBuilder(cluster_name, generated_at=generated_at, vcenter_host=vcenter_host)
    for host_name in host_names:
        builder.register_host(host_name, adapters_by_host[host_name])

    add_index_page(builder, summary_rows, generated_at, device_rows_by_host)
    log("Pagina inicial adicionada ao relatorio.", 2, debug_level)

    for host_name in host_names:
        records = adapter_records_by_host[host_name]

        old_devices_by_canonical = None
        if host_name in old_hosts:
            old_devices_by_canonical = {d["canonical_name"]: d for d in old_hosts[host_name]}

        add_host_summary_page(builder, device_rows_by_host[host_name], host_name, generated_at, old_devices_by_canonical)
        log(f"  - Resumo do Host {host_name} adicionado ao relatorio.", 2, debug_level)

        add_storage_adapters_page(builder, [record["summary"] for record in records], host_name, generated_at)
        log(f"  - Storage Adapters de {host_name} adicionado ao relatorio.", 2, debug_level)

        add_storage_devices_page(builder, device_rows_by_host[host_name], host_name, generated_at)
        log(f"  - Storage Devices de {host_name} adicionado ao relatorio.", 2, debug_level)

        for record in records:
            add_adapter_detail_page(builder, record, host_name, generated_at)
            log(f"    - Adapter {record['summary']['Adapter']} adicionado ao relatorio.", 2, debug_level)

    # Hosts com falha na coleta ficam fora do payload embutido: se este
    # relatorio for usado como baseline, eles nao aparecem como "sem LUNs".
    builder.set_raw_data(
        build_raw_data(
            cluster_name,
            generated_at,
            {name: rows for name, rows in device_rows_by_host.items() if name not in failed_hosts},
        )
    )

    divergent_hosts: list[str] = []
    if old_hosts:
        collected_hosts = [name for name in host_names if name not in failed_hosts]
        hosts_only_before = sorted(set(old_hosts) - set(host_names))
        hosts_only_after = sorted(set(collected_hosts) - set(old_hosts))
        comparison_by_host = {
            host_name: compare_host_devices(old_hosts[host_name], _normalize_device_rows(device_rows_by_host[host_name]))
            for host_name in collected_hosts
            if host_name in old_hosts
        }
        divergent_hosts = sorted(name for name, c in comparison_by_host.items() if not c["ok"])

        if comparison_by_host:
            add_validation_page(
                builder, comparison_by_host, hosts_only_before, hosts_only_after, generated_at, failed_hosts
            )
            ok_count = sum(1 for c in comparison_by_host.values() if c["ok"])
            log(
                f"Pagina de validacao adicionada: {ok_count}/{len(comparison_by_host)} host(s) sem divergencias.",
                1,
                debug_level,
            )
        else:
            log("Nenhum host em comum entre os dois relatorios; validacao nao gerada.", 1, debug_level)

    html = builder.render(page_title=f"vmware-paths-validation - {cluster_name}")
    output_path = _unique_report_path(cluster_name)
    output_path.write_text(html, encoding="utf-8")

    # Sempre exibido (mesmo com debug_level = 0): e o resultado da execucao.
    log(f"Relatorio gerado: {output_path}", 0, debug_level)
    return {"path": output_path, "divergent_hosts": divergent_hosts, "failed_hosts": failed_hosts}


def main() -> int:
    args = parse_args()
    config_path = Path(args.config)

    try:
        config = vconf.load_config(config_path)
    except FileNotFoundError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    debug_level = vconf.get_debug_level(config)

    # Carrega o template ja no inicio: se estiver faltando, falha antes de
    # conectar e coletar o cluster (em vez de so na hora de gerar o relatorio).
    try:
        hrep.load_template()
    except OSError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    all_clusters = args.cluster.strip().lower() == ALL_CLUSTERS
    if all_clusters and args.compare_with:
        # O baseline e o relatorio de UM cluster: nao ha como aplica-lo a todos.
        print(
            f"--compare-with nao pode ser usado com --cluster {ALL_CLUSTERS}: "
            "informe o cluster correspondente ao relatorio anterior.",
            file=sys.stderr,
        )
        return 1

    old_hosts: dict[str, list[dict]] = {}
    baseline_cluster: str | None = None
    if args.compare_with:
        loaded = load_baseline(Path(args.compare_with), debug_level)
        if loaded is None:
            return EXIT_ERROR
        baseline_cluster, old_hosts = loaded

    try:
        host, port, user, password = vconf.get_credentials(config, config_path)
    except Exception as exc:
        print(f"Erro ao obter credenciais do arquivo de configuracao: {exc}", file=sys.stderr)
        return 1

    log(f"Conectando ao vCenter {host}:{port} com o usuario {user}...", 1, debug_level)
    try:
        si = vconf.connect(host, port, user, password, verify_ssl=vconf.get_verify_ssl(config))
    except Exception as exc:
        print(f"Falha ao conectar no vCenter {host}: {exc}", file=sys.stderr)
        return 1

    log("Conexao estabelecida com sucesso.", 1, debug_level)

    try:
        content = si.RetrieveContent()

        if all_clusters:
            clusters = list_clusters(content)
            if not clusters:
                print("Nenhum cluster encontrado no vCenter.", file=sys.stderr)
                return 1
            log(f"{len(clusters)} cluster(s) encontrado(s). Gerando um relatorio por cluster...", 1, debug_level)
        else:
            log(f"Procurando cluster '{args.cluster}'...", 1, debug_level)
            cluster = find_cluster(content, args.cluster)
            if cluster is None:
                available = list_available_clusters(content)
                print(f"Cluster '{args.cluster}' nao encontrado no vCenter.", file=sys.stderr)
                if available:
                    print("Clusters disponiveis:", file=sys.stderr)
                    for name in available:
                        print(f"  - {name}", file=sys.stderr)
                return 1
            if baseline_cluster and cluster.name != baseline_cluster:
                print(
                    f"O relatorio informado em --compare-with e do cluster '{baseline_cluster}', "
                    f"mas o cluster atual e '{cluster.name}'. Informe o relatorio anterior do mesmo cluster.",
                    file=sys.stderr,
                )
                return EXIT_ERROR
            clusters = [cluster]

        # Cache de datastores compartilhado entre todos os hosts/clusters (ver _datastore_extents).
        datastore_cache: dict = {}
        failed: list[str] = []
        results: list[dict] = []
        for cluster in clusters:
            cluster_name = cluster.name
            try:
                data = collect_cluster(cluster, cluster_name, datastore_cache, debug_level)
                # Gera o relatorio logo apos a coleta de cada cluster: no modo
                # "all", uma falha em um cluster posterior nao perde os anteriores.
                results.append(write_cluster_report(data, old_hosts, debug_level, vcenter_host=host))
            except Exception as exc:
                if not all_clusters:
                    raise
                print(f"Falha ao processar o cluster '{cluster_name}': {exc}", file=sys.stderr)
                failed.append(cluster_name)

    finally:
        vconf.disconnect(si)
        log("Sessao com o vCenter encerrada.", 2, debug_level)

    if failed:
        print(
            f"{len(failed)} de {len(clusters)} cluster(s) com falha: {', '.join(failed)}",
            file=sys.stderr,
        )
        return EXIT_ERROR

    divergent = [name for result in results for name in result["divergent_hosts"]]
    host_failures = [name for result in results for name in result["failed_hosts"]]
    if divergent:
        print(f"Validacao com divergencia em {len(divergent)} host(s): {', '.join(divergent)}", file=sys.stderr)
    if host_failures:
        print(f"{len(host_failures)} host(s) com falha na coleta: {', '.join(host_failures)}", file=sys.stderr)
    return EXIT_ISSUES if divergent or host_failures else EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
