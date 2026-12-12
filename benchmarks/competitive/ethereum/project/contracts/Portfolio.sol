// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;
import "./vendor/token/ERC20/ERC20.sol";
import "./vendor/token/ERC721/ERC721.sol";

contract Store {
    uint public value;
    function set(uint n) external { value = n; }
}

contract Cash is ERC20 {
    constructor() ERC20("Cash","CASH") { _mint(msg.sender, 1000000); }
}

contract Ticket is ERC721 {
    constructor() ERC721("Ticket","TKT") { _mint(msg.sender, 1); }
}

// Test-only 1:1 custody with a batched deposit interface.
contract Vault {
    struct Lot { uint id; uint[] amounts; }
    IERC20 immutable cash;
    mapping(address => uint) public deposits;
    event Credit(address indexed owner, uint indexed id, uint amount);
    constructor(IERC20 token) { cash = token; }
    function fund(Lot[] calldata lots) external {
        uint total;
        for (uint i; i < lots.length; i++) {
            for (uint j; j < lots[i].amounts.length; j++) {
                uint amount = lots[i].amounts[j];
                total += amount;
                emit Credit(msg.sender, lots[i].id, amount);
            }
        }
        require(cash.transferFrom(msg.sender, address(this), total));
        deposits[msg.sender] += total;
    }
    function withdraw(uint amount) external {
        deposits[msg.sender] -= amount;
        require(cash.transfer(msg.sender, amount));
    }
}
