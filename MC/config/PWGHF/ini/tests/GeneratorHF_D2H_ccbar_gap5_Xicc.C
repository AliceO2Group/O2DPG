int External() {
    std::string path{"o2sim_Kine.root"};

    int checkPdgQuark{4};
    float ratioTrigger = 1./5.; //  event triggered out of 5
    std::array<std::array<int, 2>, 10> pdgReplParticles = {std::array{4112, 4422}, std::array{4212, 4422}, std::array{4222, 4422}, std::array{4122, 4422}, std::array{423, 4422}, std::array{4112, 4412}, std::array{4212, 4412}, std::array{4222, 4412}, std::array{4122, 4412}, std::array{423, 4412}};
    std::array<std::array<int, 2>, 10> pdgReplPartCounters = {std::array{0, 0}, std::array{0, 0}, std::array{0, 0}, std::array{0, 0}, std::array{0, 0}, std::array{0, 0}, std::array{0, 0}, std::array{0, 0}, std::array{0, 0}, std::array{0, 0}};
    std::array<float, 10> freqRepl = {0.5, 0.5, 0.5, 0.5, 0.5, 0.5, 0.5, 0.5, 0.5, 0.5};
    std::map<int, int> sumOrigReplacedParticles = {{4112, 0}, {4212, 0}, {4222, 0}, {4122, 0}, {423, 0}};

    std::array<int, 6> checkPdgHadron{4122, 4232, 4314, 4132, 4412, 4422};
    std::map<int, std::vector<std::vector<int>>> checkHadronDecays{ // sorted pdg of daughters
        {4122, {{-321, 211, 2212}, {-313, 2212}, {-321, 2224}, {211, 102134}}}, // Λc
        {4232, {{211, 211, 3312}, {211, 3324}}}, // Ξc+
        {4314, {{-211, 4232}}}, // Ξc0(2645)
        {4132, {{211, 3312}}}, // Ξc0
        {4412, {{211, 4314}, {-211, 211, 4232}, {211, 4132}, {-321, 211, 4122}, {-321, 4222}}}, // Ξcc+
        {4422, {{211, 4232}, {211, 4132}, {-321, 211, 211, 4122}}} // Ξcc++
    };

    TFile file(path.c_str(), "READ");
    if (file.IsZombie()) {
        std::cerr << "Cannot open ROOT file " << path << "\n";
        return 1;
    }

    auto tree = (TTree *)file.Get("o2sim");
    std::vector<o2::MCTrack> *tracks{};
    tree->SetBranchAddress("MCTrack", &tracks);
    o2::dataformats::MCEventHeader *eventHeader = nullptr;
    tree->SetBranchAddress("MCEventHeader.", &eventHeader);

    int nEventsMB{}, nEventsInj{};
    int nSignals{}, nSignalGoodDecay{};
    auto nEvents = tree->GetEntries();

    for (int i = 0; i < nEvents; i++) {
        tree->GetEntry(i);

        // check subgenerator information
        int subGeneratorId{-1};
        if (eventHeader->hasInfo(o2::mcgenid::GeneratorProperty::SUBGENERATORID)) {
            bool isValid = false;
            subGeneratorId = eventHeader->getInfo<int>(o2::mcgenid::GeneratorProperty::SUBGENERATORID, isValid);
            if (subGeneratorId == 0) {
                nEventsMB++;
            } else if (subGeneratorId == checkPdgQuark) {
                nEventsInj++;
            }
        }

        for (auto &track : *tracks) {
            auto pdg = track.GetPdgCode();
            auto absPdg = std::abs(pdg);
            if (std::find(checkPdgHadron.begin(), checkPdgHadron.end(), absPdg) != checkPdgHadron.end()) { // found signal
                nSignals++; // count signal PDG

                if (subGeneratorId == checkPdgQuark) {
                    for (int iRepl{0}; iRepl<6; ++iRepl) {
                        if (absPdg == pdgReplParticles[iRepl][0]) {
                            pdgReplPartCounters[iRepl][0]++;
                            sumOrigReplacedParticles[pdgReplParticles[iRepl][0]]++;
                        } else if (absPdg == pdgReplParticles[iRepl][1]) {
                            pdgReplPartCounters[iRepl][1]++;
                            sumOrigReplacedParticles[pdgReplParticles[iRepl][0]]++;
                        }
                    }
                }

                std::vector<int> pdgsDecay{};
                std::vector<int> pdgsDecayAntiPart{};
                if (track.getFirstDaughterTrackId() >= 0 && track.getLastDaughterTrackId() >= 0) {
                    for (int j{track.getFirstDaughterTrackId()}; j <= track.getLastDaughterTrackId(); ++j) {
                        auto pdgDau = tracks->at(j).GetPdgCode();
                        pdgsDecay.push_back(pdgDau);
                        if (pdgDau != 333 && pdgDau != 111) { // phi and pi0 are antiparticles of themselves
                            pdgsDecayAntiPart.push_back(-pdgDau);
                        } else {
                            pdgsDecayAntiPart.push_back(pdgDau);
                        }
                    }
                }

                std::sort(pdgsDecay.begin(), pdgsDecay.end());
                std::sort(pdgsDecayAntiPart.begin(), pdgsDecayAntiPart.end());

                for (auto &decay : checkHadronDecays[std::abs(pdg)]) {
                    if (pdgsDecay == decay || pdgsDecayAntiPart == decay) {
                        nSignalGoodDecay++;
                        break;
                    }
                }
            }
        }
    }

    std::cout << "--------------------------------\n";
    std::cout << "# Events: " << nEvents << "\n";
    std::cout << "# MB events: " << nEventsMB << "\n";
    std::cout << Form("# events injected with %d quark pair: ", checkPdgQuark) << nEventsInj << "\n";
    std::cout <<"# signal hadrons: " << nSignals << "\n";
    std::cout <<"# signal hadrons decaying in the correct channel: " << nSignalGoodDecay << "\n";

    if (nEventsMB < nEvents * (1 - ratioTrigger) * 0.95 || nEventsMB > nEvents * (1 - ratioTrigger) * 1.05) { // we put some tolerance since the number of generated events is small
        std::cerr << "Number of generated MB events different than expected\n";
        return 1;
    }
    if (nEventsInj < nEvents * ratioTrigger * 0.95 || nEventsInj > nEvents * ratioTrigger * 1.05) {
        std::cerr << "Number of generated events injected with " << checkPdgQuark << " different than expected\n";
        return 1;
    }

    float fracForcedDecays = nSignals ? float(nSignalGoodDecay) / nSignals : 0.0f;
    float uncFracForcedDecays = nSignals ? std::sqrt(fracForcedDecays * (1 - fracForcedDecays) / nSignals) : 1.0f;
    if (1 - fracForcedDecays > 0.15 + uncFracForcedDecays) { // we put some tolerance (e.g. due to oscillations which might change the final state)
        std::cerr << "Fraction of signals decaying into the correct channel " << fracForcedDecays << " lower than expected\n";
        return 1;
    }

    for (int iRepl{0}; iRepl<6; ++iRepl) {
        float numPart = sumOrigReplacedParticles[pdgReplParticles[iRepl][0]];
        float fracMeas = numPart ? float(pdgReplPartCounters[iRepl][1]) / numPart : 0.0f;
        float fracMeasUnc = (fracMeas > 0.f && numPart > 1.f) ? 2 * std::sqrt(pdgReplPartCounters[iRepl][1]) / numPart : 1.0f;
 
        if (std::abs(fracMeas - freqRepl[iRepl]) > fracMeasUnc) {
            std::cerr << "Fraction of replaced " << pdgReplParticles[iRepl][0] << " into " << pdgReplParticles[iRepl][1] << " is " << fracMeas <<" (expected "<< freqRepl[iRepl] << ") with statistical error " << fracMeasUnc << " \n";
            return 1;    
        }
    }

    return 0;
}
