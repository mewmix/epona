

Disassembly of section .init:

Disassembly of section .fini:

Disassembly of section .text:

00000000000015c0 <epona_entry>:
    15c0:	c7 01 00 00 00 00    	movl   $0x0,(%rcx)
    15c6:	48 83 fe 02          	cmp    $0x2,%rsi
    15ca:	0f 85 c4 00 00 00    	jne    1694 <epona_entry+0xd4>
    15d0:	55                   	push   %rbp
    15d1:	48 89 e5             	mov    %rsp,%rbp
    15d4:	41 57                	push   %r15
    15d6:	41 56                	push   %r14
    15d8:	41 55                	push   %r13
    15da:	41 54                	push   %r12
    15dc:	53                   	push   %rbx
    15dd:	50                   	push   %rax
    15de:	48 8b 07             	mov    (%rdi),%rax
    15e1:	48 8b 50 08          	mov    0x8(%rax),%rdx
    15e5:	48 3b 15 4c 13 00 00 	cmp    0x134c(%rip),%rdx        # 2938 <PyLong_Type>
    15ec:	0f 85 d0 00 00 00    	jne    16c2 <epona_entry+0x102>
    15f2:	c7 45 d4 00 00 00 00 	movl   $0x0,-0x2c(%rbp)
    15f9:	48 8d 75 d4          	lea    -0x2c(%rbp),%rsi
    15fd:	48 89 fb             	mov    %rdi,%rbx
    1600:	48 89 c7             	mov    %rax,%rdi
    1603:	49 89 ce             	mov    %rcx,%r14
    1606:	e8 85 01 00 00       	call   1790 <PyLong_AsLongLongAndOverflow@plt>
    160b:	4c 89 f1             	mov    %r14,%rcx
    160e:	83 7d d4 00          	cmpl   $0x0,-0x2c(%rbp)
    1612:	0f 85 aa 00 00 00    	jne    16c2 <epona_entry+0x102>
    1618:	48 89 de             	mov    %rbx,%rsi
    161b:	48 83 f8 ff          	cmp    $0xffffffffffffffff,%rax
    161f:	74 7c                	je     169d <epona_entry+0xdd>
    1621:	48 8b 7e 08          	mov    0x8(%rsi),%rdi
    1625:	48 8b 57 08          	mov    0x8(%rdi),%rdx
    1629:	48 3b 15 08 13 00 00 	cmp    0x1308(%rip),%rdx        # 2938 <PyLong_Type>
    1630:	0f 85 8c 00 00 00    	jne    16c2 <epona_entry+0x102>
    1636:	c7 45 d0 00 00 00 00 	movl   $0x0,-0x30(%rbp)
    163d:	48 8d 75 d0          	lea    -0x30(%rbp),%rsi
    1641:	49 89 c7             	mov    %rax,%r15
    1644:	e8 47 01 00 00       	call   1790 <PyLong_AsLongLongAndOverflow@plt>
    1649:	4c 89 f1             	mov    %r14,%rcx
    164c:	83 7d d0 00          	cmpl   $0x0,-0x30(%rbp)
    1650:	75 70                	jne    16c2 <epona_entry+0x102>
    1652:	48 89 c3             	mov    %rax,%rbx
    1655:	48 85 c0             	test   %rax,%rax
    1658:	74 68                	je     16c2 <epona_entry+0x102>
    165a:	4c 89 f8             	mov    %r15,%rax
    165d:	48 83 fb ff          	cmp    $0xffffffffffffffff,%rbx
    1661:	75 18                	jne    167b <epona_entry+0xbb>
    1663:	e8 38 01 00 00       	call   17a0 <PyErr_Occurred@plt>
    1668:	48 85 c0             	test   %rax,%rax
    166b:	75 4d                	jne    16ba <epona_entry+0xfa>
    166d:	4c 89 f8             	mov    %r15,%rax
    1670:	4c 89 f9             	mov    %r15,%rcx
    1673:	48 f7 d9             	neg    %rcx
    1676:	4c 89 f1             	mov    %r14,%rcx
    1679:	70 47                	jo     16c2 <epona_entry+0x102>
    167b:	48 89 c1             	mov    %rax,%rcx
    167e:	48 09 d9             	or     %rbx,%rcx
    1681:	48 c1 e9 20          	shr    $0x20,%rcx
    1685:	74 52                	je     16d9 <epona_entry+0x119>
    1687:	48 99                	cqto
    1689:	48 f7 fb             	idiv   %rbx
    168c:	49 89 d6             	mov    %rdx,%r14
    168f:	49 89 c4             	mov    %rax,%r12
    1692:	eb 4f                	jmp    16e3 <epona_entry+0x123>
    1694:	c7 01 01 00 00 00    	movl   $0x1,(%rcx)
    169a:	31 c0                	xor    %eax,%eax
    169c:	c3                   	ret
    169d:	49 89 c7             	mov    %rax,%r15
    16a0:	e8 fb 00 00 00       	call   17a0 <PyErr_Occurred@plt>
    16a5:	48 89 de             	mov    %rbx,%rsi
    16a8:	4c 89 f1             	mov    %r14,%rcx
    16ab:	48 89 c2             	mov    %rax,%rdx
    16ae:	4c 89 f8             	mov    %r15,%rax
    16b1:	48 85 d2             	test   %rdx,%rdx
    16b4:	0f 84 67 ff ff ff    	je     1621 <epona_entry+0x61>
    16ba:	e8 f1 00 00 00       	call   17b0 <PyErr_Clear@plt>
    16bf:	4c 89 f1             	mov    %r14,%rcx
    16c2:	c7 01 01 00 00 00    	movl   $0x1,(%rcx)
    16c8:	31 c0                	xor    %eax,%eax
    16ca:	48 83 c4 08          	add    $0x8,%rsp
    16ce:	5b                   	pop    %rbx
    16cf:	41 5c                	pop    %r12
    16d1:	41 5d                	pop    %r13
    16d3:	41 5e                	pop    %r14
    16d5:	41 5f                	pop    %r15
    16d7:	5d                   	pop    %rbp
    16d8:	c3                   	ret
    16d9:	31 d2                	xor    %edx,%edx
    16db:	f7 f3                	div    %ebx
    16dd:	41 89 d6             	mov    %edx,%r14d
    16e0:	41 89 c4             	mov    %eax,%r12d
    16e3:	4d 89 f5             	mov    %r14,%r13
    16e6:	49 31 dd             	xor    %rbx,%r13
    16e9:	49 c1 fd 3f          	sar    $0x3f,%r13
    16ed:	49 21 dd             	and    %rbx,%r13
    16f0:	4d 85 f6             	test   %r14,%r14
    16f3:	4d 0f 44 ee          	cmove  %r14,%r13
    16f7:	bf 02 00 00 00       	mov    $0x2,%edi
    16fc:	e8 bf 00 00 00       	call   17c0 <PyTuple_New@plt>
    1701:	48 85 c0             	test   %rax,%rax
    1704:	74 c2                	je     16c8 <epona_entry+0x108>
    1706:	49 89 c7             	mov    %rax,%r15
    1709:	48 b8 00 00 00 00 00 	movabs $0x8000000000000000,%rax
    1710:	00 00 80
    1713:	48 21 c3             	and    %rax,%rbx
    1716:	4c 31 f3             	xor    %r14,%rbx
    1719:	31 c9                	xor    %ecx,%ecx
    171b:	48 39 c3             	cmp    %rax,%rbx
    171e:	0f 97 c1             	seta   %cl
    1721:	49 29 cc             	sub    %rcx,%r12
    1724:	4c 89 e7             	mov    %r12,%rdi
    1727:	e8 a4 00 00 00       	call   17d0 <PyLong_FromLongLong@plt>
    172c:	48 85 c0             	test   %rax,%rax
    172f:	74 35                	je     1766 <epona_entry+0x1a6>
    1731:	4d 01 ee             	add    %r13,%r14
    1734:	4c 89 ff             	mov    %r15,%rdi
    1737:	31 f6                	xor    %esi,%esi
    1739:	48 89 c2             	mov    %rax,%rdx
    173c:	e8 9f 00 00 00       	call   17e0 <PyTuple_SetItem@plt>
    1741:	4c 89 f7             	mov    %r14,%rdi
    1744:	e8 87 00 00 00       	call   17d0 <PyLong_FromLongLong@plt>
    1749:	48 85 c0             	test   %rax,%rax
    174c:	74 18                	je     1766 <epona_entry+0x1a6>
    174e:	be 01 00 00 00       	mov    $0x1,%esi
    1753:	4c 89 ff             	mov    %r15,%rdi
    1756:	48 89 c2             	mov    %rax,%rdx
    1759:	e8 82 00 00 00       	call   17e0 <PyTuple_SetItem@plt>
    175e:	4c 89 f8             	mov    %r15,%rax
    1761:	e9 64 ff ff ff       	jmp    16ca <epona_entry+0x10a>
    1766:	4c 89 ff             	mov    %r15,%rdi
    1769:	e8 82 00 00 00       	call   17f0 <Py_DecRef@plt>
    176e:	e9 55 ff ff ff       	jmp    16c8 <epona_entry+0x108>

Disassembly of section .plt:
