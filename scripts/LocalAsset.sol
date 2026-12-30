// SPDX-License-Identifier: Apache-2.0
pragma solidity 0.7.6;

import {ERC20} from "@openzeppelin/contracts/token/ERC20/ERC20.sol";

// In-memory fixture only. Both domains use 6-decimal ERC-20 test tokens.
// The local TokenMinterV2 is the only address allowed to mint and burn.
contract LocalAsset is ERC20 {
    address private immutable minter;

    constructor(address minter_, uint256 initialSupply) ERC20("Local test token", "TEST") {
        minter = minter_;
        _setupDecimals(6);
        if (initialSupply > 0) _mint(msg.sender, initialSupply);
    }

    function mint(address to, uint256 amount) external returns (bool) {
        require(msg.sender == minter, "only local minter");
        _mint(to, amount);
        return true;
    }

    function burn(uint256 amount) external {
        require(msg.sender == minter, "only local minter");
        _burn(msg.sender, amount);
    }
}
