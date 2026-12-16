import json

import pytest

from esxi_netinit.configdata import ConfigData
from esxi_netinit.esxhost import ESXHost
from esxi_netinit.main import main
from esxi_netinit.network_data import NetworkData
from esxi_netinit.nic import NIC


@pytest.fixture
def config_dir(tmp_path, network_data_multi_phy, meta_data):
    (tmp_path / "network_data.json").write_text(json.dumps(network_data_multi_phy))
    (tmp_path / "meta_data.json").write_text(json.dumps(meta_data))
    return tmp_path


@pytest.fixture
def esx(mocker, network_data_multi_phy):
    instance = mocker.patch("esxi_netinit.main.ESXConfig", autospec=True).return_value
    networks = NetworkData(network_data_multi_phy).networks
    instance.management_network = networks[0]
    instance.other_networks = networks[1:]
    return instance


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("all_networks", [False, True])
def test_main_cleans_before_creating_management(
    config_dir, esx, mocker, dry_run, all_networks
):
    (config_dir / "user_data").touch()
    config = ConfigData(configure_all_networks=all_networks)
    load_user_data = mocker.patch("esxi_netinit.main.UserData.from_yaml_file")
    load_user_data.return_value.configdata = config

    main(config_dir, dry_run=dry_run)

    expected = [
        mocker.call.configure_hostname(),
        mocker.call.clean_all_network_setup(),
        mocker.call.configure_interface(
            esx.management_network,
            config.management_vswitch,
            config.management_portgroup,
        ),
        mocker.call.configure_default_route(),
        mocker.call.configure_requested_dns(),
    ]
    if all_networks:
        expected.extend(
            mocker.call.configure_interface(net) for net in esx.other_networks
        )
    expected.append(mocker.call.configure_static_routes())
    assert esx.mock_calls == expected


def test_missing_additional_uplink_leaves_management_configured(
    config_dir, network_data_multi_phy, mocker
):
    (config_dir / "user_data").touch()
    load_user_data = mocker.patch("esxi_netinit.main.UserData.from_yaml_file")
    load_user_data.return_value.configdata = ConfigData(configure_all_networks=True)
    host = mocker.Mock(spec=ESXHost)
    mocker.patch("esxi_netinit.esxconfig.ESXHost", return_value=host)
    find_nic = mocker.patch("esxi_netinit.esxconfig.NICList").return_value.find_by_mac
    management = NetworkData(network_data_multi_phy).networks[0]
    find_nic.side_effect = [
        NIC(
            name="vmnic0",
            status="Up",
            link="Up",
            mac=management.link.ethernet_mac_address,
        ),
        ValueError("Missing NIC"),
    ]

    with pytest.raises(ValueError, match="Missing NIC"):
        main(config_dir, dry_run=False)

    host.clean_all_network_setup.assert_called_once_with()
    host.add_ip_interface.assert_called_once_with(
        management.id,
        "Management Network",
        management.link.ethernet_mac_address,
        management.link.mtu,
    )
    host.set_static_ipv4.assert_called_once_with(
        management.id, management.ip_address, management.netmask
    )
    host.configure_static_route.assert_called_once_with("172.31.31.1", "default")
    host.configure_dns.assert_called_once_with(servers=["10.8.255.164", "10.8.255.165"])


def test_cleanup_failure_prevents_recreation(config_dir, esx):
    esx.clean_all_network_setup.side_effect = RuntimeError("Cleanup failed")

    with pytest.raises(RuntimeError, match="Cleanup failed"):
        main(config_dir, dry_run=False)

    esx.configure_interface.assert_not_called()
    esx.configure_default_route.assert_not_called()
    esx.configure_requested_dns.assert_not_called()
    esx.configure_static_routes.assert_not_called()
