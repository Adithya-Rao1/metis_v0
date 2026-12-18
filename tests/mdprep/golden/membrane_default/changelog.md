# Change log

## Protocol | Simulation stages
- Energy minimization: steepest descent, restraint 1000 kJ/mol/nm²
- NVT: 0.1 ns, restraint 1000 kJ/mol/nm²
- NPT 1: 0.2 ns, restraint 1000 kJ/mol/nm²
- NPT 2: 0.2 ns, restraint 200 kJ/mol/nm²
- NPT 3: 2 ns, restraint 100 kJ/mol/nm²
- NPT 4: 5 ns, restraint 50 kJ/mol/nm²
- Production: 50 ns, unrestrained

## Protocol | Integration and coupling
- Time step: 2 fs
- Constraints: h-bonds (LINCS)
- Temperature: 310.0 K
- Thermostat: V-rescale, tau_t 1.0 ps
- Pressure: 1 bar (semiisotropic)
- Barostat: C-rescale, tau_p 5.0 ps
- Initial velocities: generated at 310.0 K, seed 20260101
- Electrostatics: PME, cutoff 1.0 nm
- van der Waals: force-switch 0.9 to 1.0 nm
- Restraint reference: energy-minimized structure
