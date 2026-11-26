#include "KfProfile.h"
#include <chrono>
#include <fstream>
#include <iomanip>
#include <mutex>
#include <thread>
#include <sys/resource.h>
#include <cstdlib>
#include <atomic>
#include <iostream>
namespace ORB_SLAM3 { namespace kfprofile {
#if ORB_KF_PROFILER
namespace { std::mutex logMutex; }
void event(const char* kind,double start,std::uint64_t uid,unsigned long id,
           double sensor,const Payload& p,long long value,int status) {
    const double end=now();
    std::lock_guard<std::mutex> lock(logMutex);
    static std::ofstream stream;
    static std::uint64_t sequence=0;
    if(!stream.is_open()) {
        stream.exceptions(std::ios::badbit | std::ios::failbit);
        stream.open("profile_events.csv",std::ios::out | std::ios::trunc);
        stream << "seq,kind,start_s,end_s,uid,kf_id,sensor_s,descriptor_bytes,"
                  "vector_capacity_bytes,grid_capacity_bytes,feature_index_capacity_bytes,"
                  "bow_entries,feature_nodes,value,status,thread\n";
        stream << std::fixed << std::setprecision(9);
    }
    stream << ++sequence << ',' << kind << ',' << (start ? start : end) << ','
           << end << ',' << uid << ',' << id << ',' << sensor << ','
           << p.descriptor << ',' << p.vectors << ',' << p.grids << ','
           << p.indices << ',' << p.bow << ',' << p.nodes << ',' << value
           << ',' << status << ',' << std::this_thread::get_id() << '\n';
    stream.flush();
}
double now() {
    return std::chrono::duration<double>(
        std::chrono::steady_clock::now().time_since_epoch()).count();
}

Resources resources() {
    Resources r;struct rusage u{};getrusage(RUSAGE_THREAD,&u);
    r.user=u.ru_utime.tv_sec+u.ru_utime.tv_usec*1e-6;
    r.system=u.ru_stime.tv_sec+u.ru_stime.tv_usec*1e-6;r.minor=u.ru_minflt;r.major=u.ru_majflt;
    std::ifstream f("/proc/self/io");std::string k;std::uint64_t v;int fields=0;
    while(f>>k>>v) {if(k=="rchar:"){r.rchar=v;++fields;}if(k=="read_bytes:"){r.read_bytes=v;++fields;}
        if(k=="syscr:"){r.reads=v;++fields;}}
    r.io_valid=fields==3;return r;
}
bool detail() {static const bool enabled=[](){const char* p=std::getenv("ORB_PROFILE_DETAIL");return p && std::string(p)=="1";}();return enabled;}
void observation(const char* kind,double start,std::uint64_t object,double sensor,
                 long long count,long long auxiliary,int status,std::uint64_t digest,
                 const Resources* before) noexcept {
    // Timestamp/resource endpoints exclude this row's serialized logging cost.
    const double end=now();Resources after;if(before) after=resources();
    static std::atomic<unsigned long> lost(0);
    try {
        std::lock_guard<std::mutex> lock(logMutex);static std::ofstream out;static std::uint64_t seq=0;
        if(!out.is_open()) {
            out.exceptions(std::ios::badbit|std::ios::failbit);out.open("profile_observations.csv");
            out<<"seq,kind,start_s,end_s,object_id,sensor_s,count,auxiliary,status,digest,thread,user_s,system_s,minor_faults,major_faults,rchar,read_bytes,syscr,resource_valid,lost_rows\n";
            out<<std::fixed<<std::setprecision(9);
        }
        out<<++seq<<','<<kind<<','<<(start?start:end)<<','<<end<<','<<object<<','<<sensor<<','<<count<<','<<auxiliary
           <<','<<status<<','<<digest<<','<<std::this_thread::get_id();
        if(before) out<<','<<after.user-before->user<<','<<after.system-before->system<<','<<after.minor-before->minor
            <<','<<after.major-before->major<<','<<(after.io_valid&&before->io_valid?after.rchar-before->rchar:0)
            <<','<<(after.io_valid&&before->io_valid?after.read_bytes-before->read_bytes:0)
            <<','<<(after.io_valid&&before->io_valid?after.reads-before->reads:0)<<','<<(after.io_valid&&before->io_valid?1:0);
        else out<<",,,,,,,,0";
        out<<','<<lost.load()<<'\n';out.flush();
    } catch(...) {++lost;std::cerr<<"ORB profiler observation write failed\n";}
}
Scope::Scope(const char* kind,std::uint64_t object,double sensor,bool resource):
    kind_(kind),object_(object),sensor_(sensor),resources_(resource) {
    observation(kind,0,object,sensor,0,0,-2,0); // Begin marker, not a completed duration.
    if(resources_) before_=resources();start_=now();
}
Scope::~Scope(){finish();}
void Scope::finish() {if(!finished_){finished_=true;observation(kind_,start_,object_,sensor_,count,auxiliary,status,0,resources_?&before_:nullptr);}}
GBAScope::GBAScope(): start_(now()) { ORB_KF_EVENT("gba_begin",start_); }
GBAScope::~GBAScope() { ORB_KF_EVENT("gba_end",start_); }
#endif
}}
