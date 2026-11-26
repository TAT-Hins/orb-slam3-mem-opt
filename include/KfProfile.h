#ifndef ORB_KF_PROFILE_H
#define ORB_KF_PROFILE_H
#include "KfExperimentConfig.h"
#include <cstdint>
#include <cstring>
#include <vector>
#include <string>
namespace ORB_SLAM3 { namespace kfprofile {
double now();
struct Payload {
    std::uint64_t descriptor=0, vectors=0, grids=0, indices=0, bow=0, nodes=0;
    std::uint64_t capacity() const { return descriptor+vectors+grids+indices; }
};
void event(const char* kind, double start=0, std::uint64_t uid=0,
           unsigned long id=0, double sensor=0, const Payload& p=Payload(),
           long long value=0, int status=0);

// All new observations are compiled out, including argument evaluation, when PF is OFF.
#if ORB_KF_PROFILER
struct Resources {
    double user=0, system=0;
    long minor=0, major=0;
    std::uint64_t rchar=0, read_bytes=0, reads=0;
    bool io_valid=false;
};
Resources resources();
bool detail();
void observation(const char* kind,double start,std::uint64_t object,double sensor,
                 long long count,long long auxiliary,int status,std::uint64_t digest,
                 const Resources* before=nullptr) noexcept;
class Scope {
    const char* kind_; double start_; std::uint64_t object_; double sensor_;
    bool resources_,finished_=false; Resources before_;
public:
    long long count=0,auxiliary=0; int status=-1;
    Scope(const char* kind,std::uint64_t object=0,double sensor=0,bool resource=false);
    ~Scope();
    void finish();
    Scope(const Scope&)=delete; Scope& operator=(const Scope&)=delete;
};
inline std::uint64_t mix(std::uint64_t h,std::uint64_t v) { return (h^v)*1099511628211ULL; }
template<class Descriptors>void input(const char* kind,std::uint64_t id,double sensor,const Descriptors& d) {
    if(!detail())return;std::uint64_t h=1469598103934665603ULL;
    for(const auto& x:d) {h=mix(h,x.rows);h=mix(h,x.cols);h=mix(h,x.type());
        for(int row=0;row<x.rows;++row)for(size_t j=0;j<static_cast<size_t>(x.cols)*x.elemSize();++j)h=mix(h,x.ptr(row)[j]);}
    observation(kind,0,id,sensor,d.size(),0,1,h);
}
template<class Bow,class Features>void bow(const char* kind,std::uint64_t id,double sensor,
                                         const Bow& b,const Features& f) {
    if(!detail()) return;
    std::uint64_t h=1469598103934665603ULL;
    for(const auto& x:b) {std::uint64_t bits=0;static_assert(sizeof(x.second)==8,"Expected double weights");
        std::memcpy(&bits,&x.second,8);h=mix(mix(h,x.first),bits);}
    for(const auto& x:f) {h=mix(h,x.first);h=mix(h,x.second.size());for(auto v:x.second)h=mix(h,v);}
    observation(kind,0,id,sensor,b.size(),f.size(),1,h);
}
template<class Container>void candidates(const char* kind,std::uint64_t id,double sensor,const Container& c) {
    if(!detail()) return;
    std::uint64_t h=1469598103934665603ULL;long long rank=0;
    for(auto k:c) {h=mix(h,k->mnId);observation((std::string(kind)+"_candidate").c_str(),0,id,sensor,k->mnId,rank++,1,0);}
    observation(kind,0,id,sensor,c.size(),0,1,h);
}
#endif

// Measurement only: neither delays nor joins a worker.
class GBAScope {
    double start_;
public:
    GBAScope();
    ~GBAScope();
};
}}
#if ORB_KF_PROFILER
#define ORB_KF_EVENT(...) ::ORB_SLAM3::kfprofile::event(__VA_ARGS__)
#define ORB_OBS_SCOPE(name, ...) ::ORB_SLAM3::kfprofile::Scope name(__VA_ARGS__)
#define ORB_OBS(...) ::ORB_SLAM3::kfprofile::observation(__VA_ARGS__)
#define ORB_OBS_BOW(...) ::ORB_SLAM3::kfprofile::bow(__VA_ARGS__)
#define ORB_OBS_INPUT(...) ::ORB_SLAM3::kfprofile::input(__VA_ARGS__)
#define ORB_OBS_CANDIDATES(...) ::ORB_SLAM3::kfprofile::candidates(__VA_ARGS__)
#define ORB_OBS_SET(name, field, value) name.field=(value)
#define ORB_OBS_FINISH(name) name.finish()
#else
#define ORB_KF_EVENT(...) do {} while (0)
#define ORB_OBS_SCOPE(...) do {} while (0)
#define ORB_OBS(...) do {} while (0)
#define ORB_OBS_BOW(...) do {} while (0)
#define ORB_OBS_INPUT(...) do {} while (0)
#define ORB_OBS_CANDIDATES(...) do {} while (0)
#define ORB_OBS_SET(...) do {} while (0)
#define ORB_OBS_FINISH(...) do {} while (0)
#endif
#endif
