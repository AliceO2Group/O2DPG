///////////////////////////////////////////////////////////////////////////////
///
///  authors: Rashi Gupta (rashi.gupta@cern.ch)
///           Ravindra Singh (ravindra.singh@cern.ch)
///////////////////////////////////////////////////////////////////////////////

#if !defined(__CLING__) || defined(__ROOTCLING__)
#include "FairGenerator.h"
#include "FairPrimaryGenerator.h"
#include "Generators/GeneratorPythia8.h"
#include "Generators/GeneratorPythia8Param.h"
#include "TRandom.h"
#include "TMath.h"
#include "TString.h"
#include "TSystem.h"
#include <fairlogger/Logger.h>
#include <cmath>
#include <string>
#include <vector>
#endif

#include "Pythia8/Pythia.h"

class GeneratorPythia8Box : public o2::eventgen::GeneratorPythia8
{
 public:
  static constexpr int kSubGenMB = 0;       // pure minimum-bias event
  static constexpr int kSubGenInjected = 1; // minimum bias + injected pi0/eta
  static constexpr int kInjectedStatus = 11; // generator status given to injected pi0/eta

  GeneratorPythia8Box(std::vector<int> pdgList, int nInject = 3,
                      float ptMin = 0.1, float ptMax = 50.0,
                      float etaMin = -0.8, float etaMax = 0.8,
                      float fractionMB = 0.2, bool forceDalitz = false,
                      bool withUnderlyingEvent = true)
    : mPdgList(pdgList), mNInject(nInject),
      mPtMin(ptMin), mPtMax(ptMax),
      mEtaMin(etaMin), mEtaMax(etaMax),
      mFractionMB(fractionMB), mForceDalitz(forceDalitz),
      mWithUnderlyingEvent(withUnderlyingEvent)
  {
    if (mFractionMB < 0. || mFractionMB > 1.) {
      LOG(fatal) << "GeneratorPythia8Box: fractionMB must be in [0,1], got " << mFractionMB;
    }
  }

  ~GeneratorPythia8Box() override = default;

  bool Init() override
  {
    addSubGenerator(kSubGenMB, "Minimum bias");
    addSubGenerator(kSubGenInjected, mWithUnderlyingEvent ? "Minimum bias + injected pi0/eta" : "Injected pi0/eta only");

    // main Pythia (minimum bias) is configured and initialised by the base class
    if (!o2::eventgen::GeneratorPythia8::Init()) {
      return false;
    }

    //    dedicated decay-only Pythia for the injected particles. It reads the same
    //    config so that general decay settings are identical; process-level
    //    settings in that file are ignored with ProcessLevel:all = off.
    auto& param = o2::eventgen::GeneratorPythia8Param::Instance();
    TString cfg = param.config.c_str();
    gSystem->ExpandPathName(cfg);

    mPythiaGun.readString("ProcessLevel:all = off");
    if (!mPythiaGun.readFile(cfg.Data(), true)) {
      LOG(fatal) << "GeneratorPythia8Box: failed to read config for decayer: " << cfg;
      return false;
    }
    mPythiaGun.readString("ProcessLevel:all = off"); // in case the config overrides it
    mPythiaGun.readString("Next:numberCount = 0");
    if (mForceDalitz) {
      // only channels with an electron, for the injected particles only
      mPythiaGun.readString("111:onMode = off");
      mPythiaGun.readString("111:onIfAny = 11");
      mPythiaGun.readString("221:onMode = off");
      mPythiaGun.readString("221:onIfAny = 11");
    }

    // seed the decayer from gRandom (which o2-sim seeds from --seed),
    // otherwise every job/timeframe reuses the Pythia default seed
    const int seed = static_cast<int>(gRandom->Integer(900000000)) + 1;
    mPythiaGun.readString("Random:setSeed = on");
    mPythiaGun.readString("Random:seed = " + std::to_string(seed));

    if (!mPythiaGun.init()) {
      LOG(fatal) << "GeneratorPythia8Box: failed to init decay-only Pythia";
      return false;
    }
    LOG(info) << "GeneratorPythia8Box: MB fraction " << mFractionMB << ", injecting " << mNInject
              << " particles/event, pT [" << mPtMin << "," << mPtMax << "] GeV/c, eta [" << mEtaMin
              << "," << mEtaMax << "], forceDalitz " << mForceDalitz << ", underlying MB event in injected events "
              << mWithUnderlyingEvent << ", decayer seed " << seed;
    return true;
  }

 protected:
  Bool_t generateEvent() override
  {
    // exact fraction of pure MB events, evenly spread (0.2 -> every 5th event)
    const bool isMB = std::floor((mNGenerated + 1) * mFractionMB) > std::floor(mNGenerated * mFractionMB);
    ++mNGenerated;

    // ===== 1. minimum-bias event (pure MB events, or underlying event) =====
    constexpr int kMaxTrials = 1000;
    bool ok = false;
    if (isMB || mWithUnderlyingEvent) {
      for (int trial = 0; trial < kMaxTrials && !ok; ++trial) {
        ok = mPythia.next();
      }
      if (!ok) {
        LOG(error) << "GeneratorPythia8Box: Pythia failed to generate an event";
        return false;
      }
    } else {
      mPythia.event.reset(); // empty record: only the system entry at index 0
    }

    if (isMB) {
      notifySubGenerator(kSubGenMB);
      return true;
    }

    // ===== 2. inject pi0/eta into the decay-only instance and decay them =====
    ok = false;
    for (int trial = 0; trial < kMaxTrials && !ok; ++trial) {
      mPythiaGun.event.reset();
      for (int i = 0; i < mNInject; ++i) {
        const int pdg = mPdgList[gRandom->Integer(mPdgList.size())];
        const double mass = mPythiaGun.particleData.m0(pdg);
        const double pt = gRandom->Uniform(mPtMin, mPtMax);
        const double eta = gRandom->Uniform(mEtaMin, mEtaMax);
        const double phi = gRandom->Uniform(0., TMath::TwoPi());
        const double px = pt * std::cos(phi);
        const double py = pt * std::sin(phi);
        const double pz = pt * std::sinh(eta);
        const double e = std::sqrt(px * px + py * py + pz * pz + mass * mass);
        mPythiaGun.event.append(pdg, kInjectedStatus, 0, 0, px, py, pz, e, mass);
      }
      ok = mPythiaGun.moreDecays();
    }
    if (!ok) {
      LOG(error) << "GeneratorPythia8Box: decay of injected particles failed";
      return false;
    }

    // Append ALL injected particles (index >= 1) to the MB event 
    // Copying every entry keeps a fixed index shift, so mother/daughter
    // links stay consistent whatever the decay chain looks like.
    const int shift = mPythia.event.size() - 1; // gun index i -> MB index i + shift
    for (int i = 1; i < mPythiaGun.event.size(); ++i) {
      Pythia8::Particle part = mPythiaGun.event[i];
      part.mothers(part.mother1() > 0 ? part.mother1() + shift : 0,
                   part.mother2() > 0 ? part.mother2() + shift : 0);
      part.daughters(part.daughter1() > 0 ? part.daughter1() + shift : 0,
                     part.daughter2() > 0 ? part.daughter2() + shift : 0);
      mPythia.event.append(part);
    }

    notifySubGenerator(kSubGenInjected);
    return true;
  }

 private:
  std::vector<int> mPdgList;
  int mNInject;
  double mPtMin, mPtMax;
  double mEtaMin, mEtaMax;
  double mFractionMB;
  bool mForceDalitz;
  bool mWithUnderlyingEvent;
  unsigned long long mNGenerated = 0;

  Pythia8::Pythia mPythiaGun{"../share/Pythia8/xmldoc", false}; // decay-only instance, no banner
};

// ptMin/ptMax: flat pT range of injected pi0/eta; nInject: particles per injected event;
// fractionMB: fraction of pure minimum-bias events; forceDalitz: force e+- decay channels
// of the injected pi0/eta only; withUnderlyingEvent: put the injected pi0/eta on top of a
// Pythia MB event (true) or generate them alone (false)
FairGenerator* generatePythia8Box(float ptMin = 0.1, float ptMax = 50.0, int nInject = 3,
                                  float fractionMB = 0.2, bool forceDalitz = false,
                                  bool withUnderlyingEvent = true)
{
  std::vector<int> pdgList = {111, 221};
  return new GeneratorPythia8Box(pdgList, nInject, ptMin, ptMax, -0.8, 0.8, fractionMB, forceDalitz,
                                 withUnderlyingEvent);
}
