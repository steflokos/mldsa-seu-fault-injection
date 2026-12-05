--------------------------------------------------------------------------------
-- Module Name: skraft_clk_gate
-- Project:     mldsa_mbv_project (ML-DSA fault-injection thesis)
--
-- Description: Whole-fabric clock gate controlled over a BSCAN USER register,
--              so SK-RAFT can stop the design while it injects or reads back.
--              This is the SolidKosmos reference gate (auxiliary_components/
--              bscan/README.md, "Example: clock gate on USER1"), without
--              changes, wrapped in one entity so it can be added to the block
--              design as a module reference. It uses the unmodified SolidKosmos
--              entities bscan_interface / bscan_user_register_io /
--              bscan_primitive_wrapper (Apache-2.0, see NOTICE.md).
--
-- USER register (jtag chain g_jtag_chain, default 1; the design has no debug module):
--   write, 1 bit : 1 = the clock runs, 0 = the clock is stopped
--   read,  1 bit : the enable as the BUFGCE sees it (after the synchroniser)
--   After programming the register is 0: the clock is STOPPED until the host
--   writes 1 (SK-RAFT does not write it; the host script does, after every
--   programFPGA()).
--
-- Clocking:
--   clk_i  : ungated clock from clk_wiz_0/clk_out1 (safe startup: the clock
--            wizard holds it off until its MMCM is locked). Only the two
--            synchroniser flip-flops and the BUFGCE input run on it, so the
--            clock can be enabled again.
--   gclk_o : gated clock (BUFGCE output, stops LOW). EVERY other clocked cell
--            of the design must be fed from it.
--   The JTAG bit comes from the TCK domain and is double-registered on clk_i
--   (ASYNC_REG). TCK is declared asynchronous in skraft_clock_gate.xdc.
--
-- Ports are scalar std_logic only, so this entity can be added to the block
-- design as a module reference.
--------------------------------------------------------------------------------

library IEEE;
use IEEE.STD_LOGIC_1164.ALL;

library UNISIM;
use UNISIM.VComponents.all;

entity skraft_clk_gate is
  Generic (
    g_jtag_chain : integer range 1 to 4 := 1
  );
  Port (
    clk_i  : in  std_logic;
    gclk_o : out std_logic
  );
end skraft_clk_gate;

architecture Structure of skraft_clk_gate is

  -- Clock interface metadata for IP Integrator. gclk_o carries the frequency
  -- explicitly because a module reference cannot propagate it; keep it equal
  -- to clk_wiz_0's clk_out1 (100 MHz).
  attribute X_INTERFACE_INFO      : string;
  attribute X_INTERFACE_PARAMETER : string;
  attribute X_INTERFACE_INFO      of clk_i  : signal is
    "xilinx.com:signal:clock:1.0 clk_i CLK";
  attribute X_INTERFACE_INFO      of gclk_o : signal is
    "xilinx.com:signal:clock:1.0 gclk_o CLK";
  attribute X_INTERFACE_PARAMETER of gclk_o : signal is
    "FREQ_HZ 100000000";

  signal gated_clk                    : std_ulogic;
  signal clk_en_jtag, clk_en_rb       : std_ulogic_vector(0 downto 0);
  signal clk_en_d0, clk_en_sync       : std_ulogic := '0';

  attribute ASYNC_REG : string;
  attribute ASYNC_REG of clk_en_d0, clk_en_sync : signal is "TRUE";

begin

  ----------------------------------------------------------------------------
  -- BSCAN USER register (unmodified SolidKosmos entities).
  -- sync => false: avail/ack are unused here, and the data path is never
  -- synchronised by the vendor code anyway; the CDC is done below.
  -- clk_i => '0' is therefore unused inside bscan_interface.
  ----------------------------------------------------------------------------
  u_bscan : entity work.bscan_interface
    generic map (
      jtag_chain => g_jtag_chain,
      data_len_r => 1,
      data_len_w => 1,
      sync       => false
    )
    port map (
      clk_i            => '0',
      tck_o            => open,
      drck_o           => open,
      data_to_jtag_i   => clk_en_rb,
      data_from_jtag_o => clk_en_jtag,
      ux_avail_o       => open,
      ux_ack_o         => open
    );

  ----------------------------------------------------------------------------
  -- two flip-flops: TCK to clk_i
  ----------------------------------------------------------------------------
  p_clk_en_sync : process (clk_i)
  begin
    if rising_edge(clk_i) then
      clk_en_d0   <= clk_en_jtag(0);
      clk_en_sync <= clk_en_d0;
    end if;
  end process p_clk_en_sync;

  clk_en_rb(0) <= clk_en_sync;           -- the register reads back the enable

  ----------------------------------------------------------------------------
  -- the gate: BUFGCE stops its output low (CE_TYPE stays at its default, SYNC)
  ----------------------------------------------------------------------------
  u_gate : BUFGCE
    port map (
      O  => gated_clk,
      CE => clk_en_sync,
      I  => clk_i
    );

  gclk_o <= gated_clk;

end Structure;
