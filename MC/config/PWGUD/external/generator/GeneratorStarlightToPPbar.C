// GeneratorStarlightToPPbar.C
//
// O2DPG external generator for detector/acceptance studies of
//   gamma gamma -> p pbar
// in ultra-peripheral collisions.
//
// Strategy
// --------
// 1. Let the standard O2DPG GeneratorStarlight_class generate a two-photon
//    lepton-pair event (by default gamma gamma -> mu+ mu-).
// 2. Import the STARlight daughters and reconstruct the gamma-gamma system
//       q = p(l+) + p(l-).
// 3. Remove the proxy lepton pair.
// 4. Generate an isotropic p pbar two-body state in the q rest frame.
// 5. Boost p and pbar back to the ALICE frame and transport them normally.
//
// IMPORTANT PHYSICS CAVEAT
// ------------------------
// This preserves STARlight's generated gamma-gamma-system four-momentum
// (W_gg, y_gg, pT_gg), but the W/y population still comes from the proxy
// STARlight lepton-pair channel. It is therefore NOT, by itself, a physical
// prediction for the gamma gamma -> p pbar cross section.
//
// For a production physics MC, reweight/replace the W distribution with the
// desired gamma gamma -> p pbar cross section and replace sampleCosTheta()
// with the desired differential angular distribution.
//
// Recommended default:
//   proxyConfiguration = "kTwoGammaToMuMedium"
//   extrapars           = "W_MIN = 1.88"
//
// The proton-pair threshold is 2*m_p ~= 1.87654 GeV.

R__ADD_INCLUDE_PATH($O2DPG_MC_CONFIG_ROOT/MC/config/PWGUD/external/generator)

#include "GeneratorStarlight.C"

#include "TLorentzVector.h"
#include "TRandom3.h"
#include "TMath.h"
#include "TVector3.h"

#include <algorithm>
#include <cmath>
#include <iostream>
#include <string>
#include <vector>

namespace o2
{
namespace eventgen
{

class GeneratorStarlightToPPbar_class : public GeneratorStarlight_class
{
 public:
  GeneratorStarlightToPPbar_class() = default;
  ~GeneratorStarlightToPPbar_class() override = default;

  void setProxyConfiguration(const std::string& value)
  {
    mProxyConfiguration = value;
  }

  void setSourceAbsPdg(int value)
  {
    mSourceAbsPdg = std::abs(value);
  }

  // seed = 0 -> generate an independent random seed at Init()
  void setPPbarSeed(unsigned int seed)
  {
    mRequestedPPbarSeed = seed;
  }

  bool Init() override
  {
    // This wrapper is intentionally restricted to the STARlight
    // two-photon lepton-pair configurations.
    const bool isMuonProxy =
      (mProxyConfiguration.find("kTwoGammaToMu") != std::string::npos);
    const bool isElectronProxy =
      (mProxyConfiguration.find("kTwoGammaToEl") != std::string::npos);

    if (!isMuonProxy && !isElectronProxy) {
      std::cerr
        << "[GeneratorStarlightToPPbar] ERROR: proxy configuration \""
        << mProxyConfiguration
        << "\" is not a supported two-photon lepton-pair configuration."
        << std::endl;
      return false;
    }

    mSourceAbsPdg = isElectronProxy ? 11 : 13;

    if (!GeneratorStarlight_class::Init()) {
      return false;
    }

    mActualPPbarSeed =
      (mRequestedPPbarSeed == 0) ? generateRandomSeed() : mRequestedPPbarSeed;
    mPPbarRandom.SetSeed(mActualPPbarSeed);

    std::cout
      << "[GeneratorStarlightToPPbar] Using STARlight proxy: "
      << mProxyConfiguration << std::endl
      << "[GeneratorStarlightToPPbar] Source |PDG|: "
      << mSourceAbsPdg << std::endl
      << "[GeneratorStarlightToPPbar] p pbar angular model: isotropic"
      << std::endl
      << "[GeneratorStarlightToPPbar] p pbar RNG seed: "
      << mActualPPbarSeed << std::endl
      << "[GeneratorStarlightToPPbar] WARNING: the generated W_gg/y_gg "
         "population is inherited from the proxy lepton-pair process; "
         "this is not a gamma gamma -> p pbar cross-section model."
      << std::endl;

    return true;
  }

  bool importParticles() override
  {
    // First let the standard STARlight interface import the proxy event.
    if (!GeneratorStarlight_class::importParticles()) {
      return false;
    }

    // Find the two proxy leptons. We explicitly require one particle with
    // +|PDG| and one with -|PDG|.
    int indexPositivePdg = -1;
    int indexNegativePdg = -1;

    for (size_t i = 0; i < mParticles.size(); ++i) {
      const int pdg = mParticles[i].GetPdgCode();

      if (pdg == +mSourceAbsPdg && indexPositivePdg < 0) {
        indexPositivePdg = static_cast<int>(i);
      } else if (pdg == -mSourceAbsPdg && indexNegativePdg < 0) {
        indexNegativePdg = static_cast<int>(i);
      }
    }

    if (indexPositivePdg < 0 || indexNegativePdg < 0) {
      std::cerr
        << "[GeneratorStarlightToPPbar] ERROR: could not find the proxy "
           "lepton pair (PDG +/-"
        << mSourceAbsPdg << ") in the imported STARlight event."
        << std::endl;
      return false;
    }

    const TParticle& source1 = mParticles[indexPositivePdg];
    const TParticle& source2 = mParticles[indexNegativePdg];

    TLorentzVector p1(source1.Px(), source1.Py(),
                      source1.Pz(), source1.Energy());
    TLorentzVector p2(source2.Px(), source2.Py(),
                      source2.Pz(), source2.Energy());

    // The summed proxy four-vector is the generated gamma-gamma-system
    // four-vector (in the absence of generator-level cuts on the daughters).
    const TLorentzVector q = p1 + p2;

    const double W = q.M();
    constexpr double protonMass = 0.9382720813; // GeV/c^2
    constexpr double threshold = 2.0 * protonMass;

    if (!(W > threshold)) {
      std::cerr
        << "[GeneratorStarlightToPPbar] ERROR: generated W_gg = "
        << W << " GeV is below the p pbar threshold "
        << threshold << " GeV." << std::endl
        << "[GeneratorStarlightToPPbar] Set e.g. "
           "extrapars=\"W_MIN = 1.88\" (or higher)."
        << std::endl;
      return false;
    }

    // Store pair-level information for the MC event header.
    mLastW = static_cast<float>(W);
    mLastY = static_cast<float>(q.Rapidity());
    mLastPt = static_cast<float>(q.Pt());

    // Two-body kinematics in the gamma-gamma rest frame.
    const double eStar = 0.5 * W;
    const double pStar2 = eStar * eStar - protonMass * protonMass;
    const double pStar = std::sqrt(std::max(0.0, pStar2));

    const double cosTheta = sampleCosTheta(W);
    const double sinTheta =
      std::sqrt(std::max(0.0, 1.0 - cosTheta * cosTheta));
    const double phi = 2.0 * TMath::Pi() * mPPbarRandom.Rndm();

    const double pxStar = pStar * sinTheta * std::cos(phi);
    const double pyStar = pStar * sinTheta * std::sin(phi);
    const double pzStar = pStar * cosTheta;

    TLorentzVector protonRF(+pxStar, +pyStar, +pzStar, eStar);
    TLorentzVector antiprotonRF(-pxStar, -pyStar, -pzStar, eStar);

    // Boost from the gamma-gamma rest frame back to the ALICE frame.
    const TVector3 boost = q.BoostVector();
    protonRF.Boost(boost);
    antiprotonRF.Boost(boost);

    // STARlight gives the two proxy daughters the same production vertex.
    // Use the first proxy daughter as the p pbar production vertex.
    const double vx = source1.Vx();
    const double vy = source1.Vy();
    const double vz = source1.Vz();
    const double vt = source1.T();

    // Replace the proxy final state with p and pbar.
    //
    // For the standard STARlight two-photon lepton-pair configurations
    // mParticles contains only the generated pair. We intentionally clear
    // it rather than keeping the unphysical proxy leptons.
    mParticles.clear();
    mParticles.reserve(2);

    TParticle proton(
      2212,  // PDG
      1,     // final-state status
      -1, -1,
      -1, -1,
      protonRF.Px(), protonRF.Py(), protonRF.Pz(), protonRF.E(),
      vx, vy, vz, vt);

    mParticles.push_back(proton);
    o2::mcutils::MCGenHelper::encodeParticleStatusAndTracking(
      mParticles.back(), true);

    TParticle antiproton(
      -2212, // PDG
      1,     // final-state status
      -1, -1,
      -1, -1,
      antiprotonRF.Px(), antiprotonRF.Py(),
      antiprotonRF.Pz(), antiprotonRF.E(),
      vx, vy, vz, vt);

    mParticles.push_back(antiproton);
    o2::mcutils::MCGenHelper::encodeParticleStatusAndTracking(
      mParticles.back(), true);

    return true;
  }

  // Do not call GeneratorStarlight_class::updateHeader() here.
  // Its current implementation asks mEvent.getGamma(), which is the
  // single-photon accessor and is not what we want to rely on for this
  // two-photon wrapper.
  void updateHeader(o2::dataformats::MCEventHeader* eventHeader) override
  {
    using Key = o2::dataformats::MCInfoKeys;

    eventHeader->putInfo<std::string>(Key::generator,
                                      "STARlightToPPbar");
    eventHeader->putInfo<std::string>(Key::processName,
                                      "kTwoGammaToPPbarProxy");

    eventHeader->putInfo<float>("gammaGammaMass", mLastW);
    eventHeader->putInfo<float>("gammaGammaRapidity", mLastY);
    eventHeader->putInfo<float>("gammaGammaPt", mLastPt);
    eventHeader->putInfo<std::string>("ppbarAngularModel",
                                      "isotropic");
    eventHeader->putInfo<std::string>("starlightProxyProcess",
                                      mProxyConfiguration);
  }

 private:
  // Current safe default for efficiency/template studies.
  //
  // Replace this function when a physical differential model
  // d sigma(gamma gamma -> p pbar) / d cos(theta*) is chosen.
  //
  // For an isotropic two-body final state, cos(theta*) is uniform.
  double sampleCosTheta(double /* W */)
  {
    return 2.0 * mPPbarRandom.Rndm() - 1.0;
  }

  std::string mProxyConfiguration = "kTwoGammaToMuMedium";
  int mSourceAbsPdg = 13;

  unsigned int mRequestedPPbarSeed = 0;
  unsigned int mActualPPbarSeed = 0;
  TRandom3 mPPbarRandom;

  float mLastW = -1.f;
  float mLastY = 0.f;
  float mLastPt = 0.f;
};

} // namespace eventgen
} // namespace o2


// Factory used by GeneratorExternal.
//
// Example:
// o2-sim -n 1000 -g external \
//   --configKeyValues \
//   'GeneratorExternal.fileName=GeneratorStarlightToPPbar.C;
//    GeneratorExternal.funcName=GeneratorStarlightToPPbar("kTwoGammaToMuMedium",5020,82,208,82,208,"W_MIN = 1.88")'
//
// For reproducible p pbar angular generation, pass a non-zero ppbarSeed
// as the last argument.
FairGenerator*
GeneratorStarlightToPPbar(
  std::string proxyConfiguration = "kTwoGammaToMuMedium",
  float energyCM = 5020,
  int beam1Z = 82,
  int beam1A = 208,
  int beam2Z = 82,
  int beam2A = 208,
  std::string extrapars = "W_MIN = 1.88",
  unsigned int ppbarSeed = 0)
{
  auto gen = new o2::eventgen::GeneratorStarlightToPPbar_class();

  gen->setProxyConfiguration(proxyConfiguration);
  gen->selectConfiguration(proxyConfiguration);
  gen->setCollisionSystem(
    energyCM, beam1Z, beam1A, beam2Z, beam2A);
  gen->setExtraParams(extrapars);
  gen->setPPbarSeed(ppbarSeed);

  return gen;
}
