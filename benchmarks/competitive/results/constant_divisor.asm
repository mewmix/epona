

Disassembly of section .init:

Disassembly of section .fini:

Disassembly of section .text:

00000000000015a0 <epona_entry>:
    15a0:	c7 01 00 00 00 00    	movl   $0x0,(%rcx)
    15a6:	48 83 fe 01          	cmp    $0x1,%rsi
    15aa:	75 50                	jne    15fc <epona_entry+0x5c>
    15ac:	55                   	push   %rbp
    15ad:	48 89 e5             	mov    %rsp,%rbp
    15b0:	41 57                	push   %r15
    15b2:	41 56                	push   %r14
    15b4:	41 54                	push   %r12
    15b6:	53                   	push   %rbx
    15b7:	48 83 ec 10          	sub    $0x10,%rsp
    15bb:	48 8b 3f             	mov    (%rdi),%rdi
    15be:	48 8b 47 08          	mov    0x8(%rdi),%rax
    15c2:	48 3b 05 df 12 00 00 	cmp    0x12df(%rip),%rax        # 28a8 <PyLong_Type>
    15c9:	75 1c                	jne    15e7 <epona_entry+0x47>
    15cb:	c7 45 dc 00 00 00 00 	movl   $0x0,-0x24(%rbp)
    15d2:	48 8d 75 dc          	lea    -0x24(%rbp),%rsi
    15d6:	48 89 cb             	mov    %rcx,%rbx
    15d9:	e8 22 01 00 00       	call   1700 <PyLong_AsLongLongAndOverflow@plt>
    15de:	48 89 d9             	mov    %rbx,%rcx
    15e1:	83 7d dc 00          	cmpl   $0x0,-0x24(%rbp)
    15e5:	74 1e                	je     1605 <epona_entry+0x65>
    15e7:	c7 01 01 00 00 00    	movl   $0x1,(%rcx)
    15ed:	31 c0                	xor    %eax,%eax
    15ef:	48 83 c4 10          	add    $0x10,%rsp
    15f3:	5b                   	pop    %rbx
    15f4:	41 5c                	pop    %r12
    15f6:	41 5e                	pop    %r14
    15f8:	41 5f                	pop    %r15
    15fa:	5d                   	pop    %rbp
    15fb:	c3                   	ret
    15fc:	c7 01 01 00 00 00    	movl   $0x1,(%rcx)
    1602:	31 c0                	xor    %eax,%eax
    1604:	c3                   	ret
    1605:	48 83 f8 ff          	cmp    $0xffffffffffffffff,%rax
    1609:	0f 84 a6 00 00 00    	je     16b5 <epona_entry+0x115>
    160f:	48 ba 79 78 78 78 78 	movabs $0x7878787878787879,%rdx
    1616:	78 78 78
    1619:	48 89 c1             	mov    %rax,%rcx
    161c:	48 f7 ea             	imul   %rdx
    161f:	49 89 d7             	mov    %rdx,%r15
    1622:	48 89 d0             	mov    %rdx,%rax
    1625:	48 c1 e8 3f          	shr    $0x3f,%rax
    1629:	49 c1 ff 03          	sar    $0x3,%r15
    162d:	49 01 c7             	add    %rax,%r15
    1630:	4c 89 f8             	mov    %r15,%rax
    1633:	48 c1 e0 04          	shl    $0x4,%rax
    1637:	4c 01 f8             	add    %r15,%rax
    163a:	49 89 cc             	mov    %rcx,%r12
    163d:	49 29 c4             	sub    %rax,%r12
    1640:	48 f7 d8             	neg    %rax
    1643:	4d 85 e4             	test   %r12,%r12
    1646:	4c 8d 74 01 11       	lea    0x11(%rcx,%rax,1),%r14
    164b:	4d 0f 49 f4          	cmovns %r12,%r14
    164f:	bf 02 00 00 00       	mov    $0x2,%edi
    1654:	e8 b7 00 00 00       	call   1710 <PyTuple_New@plt>
    1659:	48 85 c0             	test   %rax,%rax
    165c:	74 8f                	je     15ed <epona_entry+0x4d>
    165e:	48 89 c3             	mov    %rax,%rbx
    1661:	48 b8 00 00 00 00 00 	movabs $0x8000000000000000,%rax
    1668:	00 00 80
    166b:	31 c9                	xor    %ecx,%ecx
    166d:	49 39 c4             	cmp    %rax,%r12
    1670:	0f 97 c1             	seta   %cl
    1673:	49 29 cf             	sub    %rcx,%r15
    1676:	4c 89 ff             	mov    %r15,%rdi
    1679:	e8 a2 00 00 00       	call   1720 <PyLong_FromLongLong@plt>
    167e:	48 85 c0             	test   %rax,%rax
    1681:	74 56                	je     16d9 <epona_entry+0x139>
    1683:	48 89 df             	mov    %rbx,%rdi
    1686:	31 f6                	xor    %esi,%esi
    1688:	48 89 c2             	mov    %rax,%rdx
    168b:	e8 a0 00 00 00       	call   1730 <PyTuple_SetItem@plt>
    1690:	4c 89 f7             	mov    %r14,%rdi
    1693:	e8 88 00 00 00       	call   1720 <PyLong_FromLongLong@plt>
    1698:	48 85 c0             	test   %rax,%rax
    169b:	74 3c                	je     16d9 <epona_entry+0x139>
    169d:	be 01 00 00 00       	mov    $0x1,%esi
    16a2:	48 89 df             	mov    %rbx,%rdi
    16a5:	48 89 c2             	mov    %rax,%rdx
    16a8:	e8 83 00 00 00       	call   1730 <PyTuple_SetItem@plt>
    16ad:	48 89 d8             	mov    %rbx,%rax
    16b0:	e9 3a ff ff ff       	jmp    15ef <epona_entry+0x4f>
    16b5:	49 89 c6             	mov    %rax,%r14
    16b8:	e8 83 00 00 00       	call   1740 <PyErr_Occurred@plt>
    16bd:	48 89 c1             	mov    %rax,%rcx
    16c0:	4c 89 f0             	mov    %r14,%rax
    16c3:	48 85 c9             	test   %rcx,%rcx
    16c6:	0f 84 43 ff ff ff    	je     160f <epona_entry+0x6f>
    16cc:	e8 7f 00 00 00       	call   1750 <PyErr_Clear@plt>
    16d1:	48 89 d9             	mov    %rbx,%rcx
    16d4:	e9 0e ff ff ff       	jmp    15e7 <epona_entry+0x47>
    16d9:	48 89 df             	mov    %rbx,%rdi
    16dc:	e8 7f 00 00 00       	call   1760 <Py_DecRef@plt>
    16e1:	e9 07 ff ff ff       	jmp    15ed <epona_entry+0x4d>

Disassembly of section .plt:
