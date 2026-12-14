#! /usr/bin/env python3

### @author: Michal Broz
### @email: michal.broz@cern.ch

import argparse

parser = argparse.ArgumentParser(description='Make Starlight configuration',
                                 formatter_class=argparse.ArgumentDefaultsHelpFormatter)

parser.add_argument('--collType',default='PbPb', choices=['PbPb', 'pPb', 'Pbp', 'pp', 'OO', 'pO', 'Op', 'NeNe'],
                   help='Collision system in the LHC order: the first species is LHC beam 1, moving towards the C side (-z) at ALICE, '
                        'the second is LHC beam 2, moving towards the A side (+z). The 2025 p-O run is pO')

parser.add_argument('--eCM', type=float, default='5360',
                    help='Centre-of-mass energy')

parser.add_argument('--rapidity', default='cent', choices=['cent_rap', 'muon_rap', 'cent_eta', 'muon_eta'],
                    help='Rapidity to select')

parser.add_argument('--process',default=None, choices=['kTwoGammaToMuLow', 'kTwoGammaToElLow', 'kTwoGammaToMuMedium', 'kTwoGammaToElMedium', 'kTwoGammaToMuHigh', 'kTwoGammaToElHigh', 'kTwoGammaToRhoRho', 'kTwoGammaToF2', 'kTwoGammaToPPbar', 'kCohRhoToPi', 'kCohRhoToElEl', 'kCohRhoToMuMu', 'kCohRhoToPiWithCont', 'kCohRhoToPiFlat', 'kCohPhiToKa', 'kDirectPhiToKaKa', 'kCohPhiToEl', 'kCohOmegaTo2Pi', 'kCohOmegaTo3Pi', 'kCohOmegaToPiPiPi', 'kCohRhoPrimeTo4Pi', 'kCohJpsiToMu', 'kCohJpsiToEl', 'kCohJpsiToElRad', 'kCohJpsiToProton', 'kCohJpsiToLLbar', 'kCohJpsi4Prong', 'kCohJpsi6Prong',  'kCohPsi2sToMu','kCohPsi2sToEl', 'kCohPsi2sToMuPi', 'kCohPsi2sToElPi', 'kCohUpsilon1SToMu', 'kCohUpsilon1SToEl', 'kCohUpsilon2SToMu', 'kCohUpsilon2SToEl', 'kCohUpsilon3SToMu', 'kCohUpsilon3SToEl', 'kIncohRhoToPi', 'kIncohRhoToElEl', 'kIncohRhoToMuMu', 'kIncohRhoToPiWithCont', 'kIncohRhoToPiFlat', 'kIncohPhiToKa', 'kIncohOmegaTo2Pi', 'kIncohOmegaTo3Pi', 'kIncohOmegaToPiPiPi', 'kIncohRhoPrimeTo4Pi', 'kIncohJpsiToMu', 'kIncohJpsiToEl', 'kIncohJpsiToElRad', 'kIncohJpsiToProton', 'kIncohJpsiToLLbar', 'kIncohPsi2sToMu', 'kIncohPsi2sToEl', 'kIncohPsi2sToMuPi', 'kIncohPsi2sToElPi', 'kIncohUpsilon1SToMu', 'kIncohUpsilon1SToEl', 'kIncohUpsilon2SToMu', 'kIncohUpsilon2SToEl', 'kIncohUpsilon3SToMu', 'kIncohUpsilon3SToEl', 'kDpmjetSingleA', 'kDpmjetSingleA_Dzero', 'kDpmjetSingleA_Lc', 'kDpmjetSingleA_Dcharged', 'kDpmjetSingleA_Dstar', 'kDpmjetSingleA_Phi', 'kDpmjetSingleA_Kstar', 'kDpmjetSingleA_Jpsi', 'kDpmjetSingleC', 'kDpmjetSingleC_Dzero', 'kDpmjetSingleC_Lc', 'kDpmjetSingleC_Dcharged', 'kDpmjetSingleC_Dstar', 'kDpmjetSingleC_Phi', 'kDpmjetSingleC_Kstar', 'kDpmjetSingleC_Jpsi', 'kTauLowToL+3Pi', 'kTauLowToL-3Pi', 'kTauLowToPi+3Pi', 'kTauLowToPi-3Pi', 'kTauLowTo6Pi', 'kTauLowToElMu', 'kTauLowToElPiPi0', 'kTauLowToPoPiPi0'],
                    help='Process to switch on')


parser.add_argument('--output', default='GenStarlight.ini',
                    help='Where to write the configuration')

parser.add_argument('--extraPars', default='',
                    help='Extra parameters for SL config, separated by ";". They are passed to STARlight as they are and use its beam numbering: '
                         'STARlight beam 1 moves in +z and is the second species of --collType, STARlight beam 2 moves in -z and is the first species '
                         '(for pO: BEAM_1_GAMMA is the gamma of the oxygen, BEAM_2_GAMMA the gamma of the proton)')

parser.add_argument('--dpmjetConf', default='',
                    help='DPMJET config file')

parser.add_argument('--nOOn', action='store_true',
                    help="Enable the neutron production with nOOn")


args = parser.parse_args()

if args.nOOn:
    args.extraPars = 'BREAKUP_MODE = 4'

# (projectile Z, A, target Z, A) for each collision system; projectile = first species = LHC beam 1 (-z), target = second species = LHC beam 2 (+z)
beams = {
    'PbPb': (82, 208, 82, 208),
    'pPb':  (1, 1, 82, 208),
    'Pbp':  (82, 208, 1, 1),
    'pp':   (1, 1, 1, 1),
    'OO':   (8, 16, 8, 16),
    'pO':   (1, 1, 8, 16),
    'Op':   (8, 16, 1, 1),
    'NeNe': (10, 20, 10, 20),
}
pZ, pA, tZ, tA = beams[args.collType]

### open output file
fout = open(args.output, 'w')

### Generator
fout.write('[GeneratorExternal] \n')
if args.nOOn:
    fout.write('fileName = ${O2DPG_MC_CONFIG_ROOT}/MC/config/PWGUD/external/generator/Generator_nOOn.C \n')
    fout.write('funcName = Generator_nOOn("%s", %f, %d, %d, %d, %d, "%s")  \n' % (args.process,args.eCM ,pZ,pA,tZ,tA,args.extraPars))
else:
    if  'Psi2sToMuPi' in args.process or 'Psi2sToElPi' in args.process or 'OmegaTo3Pi' in args.process or 'JpsiToElRad' in args.process or 'Jpsi4Prong' in args.process or 'Jpsi6Prong' in args.process or 'kTau' in args.process or 'Dpmjet' in args.process:
        fout.write('fileName = ${O2DPG_MC_CONFIG_ROOT}/MC/config/PWGUD/external/generator/GeneratorStarlightToEvtGen.C \n')
        fout.write('funcName = GeneratorStarlightToEvtGen("%s", %f, %d, %d, %d, %d, "%s", "%s")  \n' % (args.process.split('_')[0],args.eCM ,pZ,pA,tZ,tA,args.extraPars,args.dpmjetConf))
    elif 'kTwoGammaToPPbar' in args.process:
        fout.write('fileName = ${O2DPG_MC_CONFIG_ROOT}/MC/config/PWGUD/external/generator/GeneratorStarlightToPPbar.C \n')
        fout.write('funcName = GeneratorStarlightToPPbar("kTwoGammaToMuMedium", %f, %d, %d, %d, %d, "W_MIN = 1.88")  \n' % (args.eCM ,pZ,pA,tZ,tA))
    else:
        fout.write('fileName = ${O2DPG_MC_CONFIG_ROOT}/MC/config/PWGUD/external/generator/GeneratorStarlight.C \n')
        fout.write('funcName = GeneratorStarlight("%s", %f, %d, %d, %d, %d, "%s", "%s")  \n' % (args.process.split('_')[0],args.eCM ,pZ,pA,tZ,tA,args.extraPars,args.dpmjetConf))

###Trigger
if not 'kDpmjet' in args.process:
    fout.write('[TriggerExternal] \n')
    fout.write('fileName = ${O2DPG_MC_CONFIG_ROOT}/MC/config/PWGUD/trigger/selectParticlesInAcceptance.C \n')
    if 'kTwoGamma' in args.process or 'kTau' in args.process:
        if args.rapidity == 'cent_eta':
            fout.write('funcName = selectDirectPartInAcc(-0.9,0.9) \n')
        if args.rapidity == 'muon_eta':
            fout.write('funcName = selectDirectPartInAcc(-4.0,-2.5) \n')
    else:
        if args.rapidity == 'cent_rap':
            fout.write('funcName = selectMotherPartInAcc(-0.9,0.9) \n')
        if args.rapidity == 'muon_rap':
            fout.write('funcName = selectMotherPartInAcc(-4.0,-2.5) \n')
        if args.rapidity == 'cent_eta':
            fout.write('funcName = selectDaughterPartInAcc(-0.9,0.9) \n')
        if args.rapidity == 'muon_eta':
            fout.write('funcName = selectDaughterPartInAcc(-4.0,-2.5) \n')
elif '_' in args.process:
    fout.write('[TriggerExternal] \n')
    fout.write('fileName = ${O2DPG_MC_CONFIG_ROOT}/MC/config/PWGUD/trigger/triggerDpmjetParticle.C \n')
    if 'Dzero' in args.process:
        fout.write('funcName = triggerDzero(-0.9,0.9) \n')
    if 'Dcharged' in args.process:
        fout.write('funcName = triggerDcharged(-0.9,0.9) \n')
    if 'Dstar' in args.process:
        fout.write('funcName = triggerDstar(-0.9,0.9) \n')
    if 'Phi' in args.process:
        fout.write('funcName = triggerPhi(-0.9,0.9) \n')
    if 'Kstar' in args.process:
        fout.write('funcName = triggerKstar(-0.9,0.9) \n')
    if 'Lc' in args.process:
        fout.write('funcName = triggerLc(-0.9,0.9) \n')
    if 'Jpsi' in args.process:
        fout.write('funcName = triggerJpsi(-0.9,0.9) \n')

### close outout file
fout.close()
