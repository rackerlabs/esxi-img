import json

import pytest

from esxi_netinit.configdata import ConfigData
from esxi_netinit.main import main
from esxi_netinit.network_data import NetworkData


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
    instance.identify_uplinks.return_value = [mocker.Mock()]
    return instance


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("all_networks", [False, True])
def test_main_validates_uplinks_then_cleans_before_creating(
    config_dir, esx, mocker, dry_run, all_networks
):
    (config_dir / "user_data").touch()
    config = ConfigData(configure_all_networks=all_networks)
    load_user_data = mocker.patch("esxi_netinit.main.UserData.from_yaml_file")
    load_user_data.return_value.configdata = config

    main(config_dir, dry_run=dry_run)

    requested = [esx.management_network]
    if all_networks:
        requested.extend(esx.other_networks)
    expected = [mocker.call.identify_uplinks(net) for net in requested]
    expected.extend(
        [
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
    )
    if all_networks:
        expected.extend(
            mocker.call.configure_interface(net) for net in esx.other_networks
        )
    expected.append(mocker.call.configure_static_routes())
    assert esx.mock_calls == expected


@pytest.mark.parametrize("missing_nic_error", [False, True])
def test_missing_management_uplink_prevents_cleanup(config_dir, esx, missing_nic_error):
    if missing_nic_error:
        esx.identify_uplinks.side_effect = ValueError("No NIC with requested MAC")
    else:
        esx.identify_uplinks.return_value = []

    with pytest.raises(ValueError):
        main(config_dir, dry_run=False)

    esx.clean_all_network_setup.assert_not_called()
    esx.configure_interface.assert_not_called()


def test_missing_additional_uplink_prevents_cleanup(config_dir, esx, mocker):
    (config_dir / "user_data").touch()
    load_user_data = mocker.patch("esxi_netinit.main.UserData.from_yaml_file")
    load_user_data.return_value.configdata = ConfigData(configure_all_networks=True)
    esx.identify_uplinks.side_effect = [[mocker.Mock()], ValueError("Missing NIC")]

    with pytest.raises(ValueError, match="Missing NIC"):
        main(config_dir, dry_run=False)

    esx.clean_all_network_setup.assert_not_called()
    esx.configure_interface.assert_not_called()


def test_cleanup_failure_prevents_recreation(config_dir, esx):
    esx.clean_all_network_setup.side_effect = RuntimeError("Cleanup failed")

    with pytest.raises(RuntimeError, match="Cleanup failed"):
        main(config_dir, dry_run=False)

    esx.configure_interface.assert_not_called()
    esx.configure_default_route.assert_not_called()
    esx.configure_requested_dns.assert_not_called()
    esx.configure_static_routes.assert_not_called()
